/*
 * sandbox_fs.c - LD_PRELOAD library for filesystem path blocking
 *
 * Compile: gcc -shared -fPIC -O2 -o sandbox_fs.so sandbox_fs.c -ldl -lpthread
 * Usage:   LD_PRELOAD=/path/to/sandbox_fs.so python script.py
 *
 * Environment variables:
 *   SANDBOX_BLOCKED_PATHS  - colon-separated paths to block (default: /app:/.apps_data:/proc:/sys)
 *   SANDBOX_DEBUG          - "1" logs to stderr
 *
 * The list is read once at load. Every program the sandboxed code starts gets this library and the same
 * list back in its environment, whatever environment the code asked for. A static program, or one
 * started through another loader, would not load the library, so it is refused.
 *
 * Limits: this is a userspace guard. Code that makes system calls itself (inline assembly, or machine
 * code written into memory) is not seen; stopping that needs a kernel boundary such as a separate user
 * or a mount namespace.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <string.h>
#include <errno.h>
#include <stdlib.h>
#include <stdio.h>
#include <stdarg.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <dirent.h>
#include <unistd.h>
#include <limits.h>
#include <pthread.h>
#include <ftw.h>
#include <utime.h>
#include <sys/time.h>
#include <time.h>
#include <sys/syscall.h>
#include <sys/auxv.h>
#include <elf.h>
#include <link.h>
#include <spawn.h>
#include <alloca.h>
#include <signal.h>
#include <sys/wait.h>

#define MAX_BLOCKED_PATHS 64
#define DEFAULT_BLOCKED_PATHS "/app:/.apps_data:/proc:/sys"

static char *blocked_paths[MAX_BLOCKED_PATHS];
static int blocked_paths_count = 0;
static int debug_enabled = 0;
static int initialized = 0;
static int init_failed = 0;  /* set when initialization fails: block everything */
static pthread_once_t init_once = PTHREAD_ONCE_INIT;

/* The two environment entries every child gets back, built once at load. */
static const char PRELOAD_KEY[] = "LD_PRELOAD=";
static const char BLOCKED_KEY[] = "SANDBOX_BLOCKED_PATHS=";
static char *preload_entry = NULL;
static char *blocked_entry = NULL;
/* The world's clock, as this process was given it; NULL when it was given none. */
static const char CLOCK_KEY[] = "SANDBOX_CLOCK_OFFSET=";
static char *clock_entry = NULL;
static char *zone_entry = NULL;
/* The dynamic loader: the one static ELF allowed to start, since it loads this library like any dynamic program. */
static char loader_path[PATH_MAX];

#define DEBUG_LOG(fmt, ...) do { \
    if (debug_enabled) { \
        fprintf(stderr, "[sandbox_fs] " fmt "\n", ##__VA_ARGS__); \
    } \
} while(0)

/* On any failure the entries stay NULL and every exec is refused. */
static int find_interpreter(struct dl_phdr_info *info, size_t size, void *data) {
    (void)size; (void)data;
    for (int i = 0; i < info->dlpi_phnum; i++) {
        if (info->dlpi_phdr[i].p_type == PT_INTERP) {
            const char *interp = (const char *)(info->dlpi_addr + info->dlpi_phdr[i].p_vaddr);
            typedef char *(*orig_realpath_fn)(const char *, char *);
            orig_realpath_fn orig_realpath = dlsym(RTLD_NEXT, "realpath");
            if (!orig_realpath || !orig_realpath(interp, loader_path)) {
                strncpy(loader_path, interp, sizeof(loader_path) - 1);
            }
            break;
        }
    }
    return 1;  /* the first object is the main program; stop there */
}

static void init_exec_environment(void) {
    Dl_info info;
    char self[PATH_MAX];
    typedef char *(*orig_realpath_fn)(const char *, char *);
    orig_realpath_fn orig_realpath = dlsym(RTLD_NEXT, "realpath");
    if (!dladdr((void *)&init_exec_environment, &info) || !info.dli_fname || !info.dli_fname[0]) {
        fprintf(stderr, "[sandbox_fs] ERROR: cannot find the sandbox library's own path; programs cannot be started\n");
        return;
    }
    if (!orig_realpath || !orig_realpath(info.dli_fname, self)) {
        strncpy(self, info.dli_fname, sizeof(self) - 1);
        self[sizeof(self) - 1] = '\0';
    }

    size_t list_len = 0;
    for (int i = 0; i < blocked_paths_count; i++) list_len += strlen(blocked_paths[i]) + 1;
    char *pre = malloc(sizeof(PRELOAD_KEY) + strlen(self));
    char *blk = malloc(sizeof(BLOCKED_KEY) + list_len + 1);
    if (!pre || !blk) {
        free(pre);
        free(blk);
        fprintf(stderr, "[sandbox_fs] ERROR: out of memory; programs cannot be started\n");
        return;
    }
    strcpy(pre, PRELOAD_KEY);
    strcat(pre, self);
    strcpy(blk, BLOCKED_KEY);
    for (int i = 0; i < blocked_paths_count; i++) {
        if (i) strcat(blk, ":");
        strcat(blk, blocked_paths[i]);
    }
    preload_entry = pre;
    blocked_entry = blk;
    /* A child started with a cleaned environment still sees the world's time. */
    for (char **e = environ; e && *e; e++) {
        if (strncmp(*e, CLOCK_KEY, sizeof(CLOCK_KEY) - 1) == 0) clock_entry = strdup(*e);
        else if (strncmp(*e, "TZ=", 3) == 0) zone_entry = strdup(*e);
    }
    dl_iterate_phdr(find_interpreter, NULL);
    DEBUG_LOG("Children get %s %s (loader %s)", preload_entry, blocked_entry, loader_path);
}

static void init_blocked_paths(void) {
    if (initialized) return;
    
    const char *debug_env = getenv("SANDBOX_DEBUG");
    debug_enabled = (debug_env && strcmp(debug_env, "1") == 0);
    
    const char *paths_env = getenv("SANDBOX_BLOCKED_PATHS");
    const char *paths = paths_env ? paths_env : DEFAULT_BLOCKED_PATHS;
    
    DEBUG_LOG("Initializing with blocked paths: %s", paths);
    
    char *paths_copy = strdup(paths);
    if (!paths_copy) {
        fprintf(stderr, "[sandbox_fs] ERROR: Failed to allocate memory for paths\n");
        fprintf(stderr, "[sandbox_fs] SECURITY: Failing closed - all paths will be blocked\n");
        init_failed = 1;
        return;
    }
    
    char *saveptr;
    char *token = strtok_r(paths_copy, ":", &saveptr);
    while (token && blocked_paths_count < MAX_BLOCKED_PATHS) {
        while (*token == ' ') token++;
        char *end = token + strlen(token) - 1;
        while (end > token && *end == ' ') *end-- = '\0';
        
        // Strip trailing slashes, or "/app/" would not block "/app/secret".
        while (end > token && *end == '/') *end-- = '\0';
        
        if (strlen(token) > 0) {
            blocked_paths[blocked_paths_count] = strdup(token);
            if (blocked_paths[blocked_paths_count]) {
                DEBUG_LOG("  Blocking path: %s", blocked_paths[blocked_paths_count]);
                blocked_paths_count++;
            }
        }
        token = strtok_r(NULL, ":", &saveptr);
    }
    
    free(paths_copy);
    init_exec_environment();
    initialized = 1;
}

static void ensure_initialized(void) {
    pthread_once(&init_once, init_blocked_paths);
}

/*
 * Resolve . and .. without following symlinks, so /workspace/../app is seen as /app.
 */
static char *normalize_path(const char *path, char *resolved, size_t resolved_size) {
    if (!path || !resolved || resolved_size == 0) return NULL;
    
    char absolute[PATH_MAX];
    if (path[0] != '/') {
        if (!getcwd(absolute, sizeof(absolute))) {
            return NULL;
        }
        size_t cwdlen = strlen(absolute);
        if (cwdlen + 1 + strlen(path) >= sizeof(absolute)) {
            return NULL;
        }
        absolute[cwdlen] = '/';
        strcpy(absolute + cwdlen + 1, path);
    } else {
        if (strlen(path) >= sizeof(absolute)) {
            return NULL;
        }
        strcpy(absolute, path);
    }
    
    char *components[PATH_MAX / 2];
    int num_components = 0;
    
    char *work = strdup(absolute);
    if (!work) return NULL;
    
    char *saveptr;
    char *token = strtok_r(work, "/", &saveptr);
    while (token) {
        if (strcmp(token, ".") == 0) {
        } else if (strcmp(token, "..") == 0) {
            if (num_components > 0) {
                num_components--;
            }
        } else if (strlen(token) > 0) {
            components[num_components++] = token;
        }
        token = strtok_r(NULL, "/", &saveptr);
    }
    
    resolved[0] = '\0';
    for (int i = 0; i < num_components; i++) {
        if (strlen(resolved) + 1 + strlen(components[i]) >= resolved_size) {
            free(work);
            return NULL;
        }
        strcat(resolved, "/");
        strcat(resolved, components[i]);
    }
    
    if (resolved[0] == '\0') {
        strcpy(resolved, "/");
    }
    
    free(work);
    return resolved;
}

/*
 * Whether the path, with symlinks followed by the original realpath, lands in a blocked path.
 * Catches chains such as /filesystem/link1 -> / and /filesystem/link2 -> link1/app.
 * Tries the full path, then the resolved parent plus the file name for a path that does not exist yet.
 */
static int is_resolved_path_blocked(const char *path) {
    if (!path) return 0;
    
    typedef char *(*orig_realpath_fn)(const char *, char *);
    orig_realpath_fn orig_realpath = dlsym(RTLD_NEXT, "realpath");
    if (!orig_realpath) {
        DEBUG_LOG("WARNING: Cannot get original realpath");
        return 0;
    }
    
    char resolved[PATH_MAX];
    
    if (orig_realpath(path, resolved) != NULL) {
        DEBUG_LOG("Resolved path %s -> %s", path, resolved);
        
        for (int i = 0; i < blocked_paths_count; i++) {
            const char *blocked = blocked_paths[i];
            size_t blocked_len = strlen(blocked);
            
            if (strncmp(resolved, blocked, blocked_len) == 0) {
                if (resolved[blocked_len] == '\0' || resolved[blocked_len] == '/') {
                    DEBUG_LOG("BLOCKED (resolved): %s -> %s (matched %s)", path, resolved, blocked);
                    return 1;
                }
            }
        }
        return 0;
    }
    
    // The path may not exist yet; resolve its parent to catch symlink chains.
    char path_copy[PATH_MAX];
    if (strlen(path) >= sizeof(path_copy)) {
        return 0;
    }
    strcpy(path_copy, path);
    
    char *last_slash = strrchr(path_copy, '/');
    if (!last_slash) {
        char cwd[PATH_MAX];
        if (getcwd(cwd, sizeof(cwd)) && orig_realpath(cwd, resolved) != NULL) {
            for (int i = 0; i < blocked_paths_count; i++) {
                const char *blocked = blocked_paths[i];
                size_t blocked_len = strlen(blocked);
                
                if (strncmp(resolved, blocked, blocked_len) == 0) {
                    if (resolved[blocked_len] == '\0' || resolved[blocked_len] == '/') {
                        DEBUG_LOG("BLOCKED (cwd resolved): cwd=%s -> %s (matched %s)", cwd, resolved, blocked);
                        return 1;
                    }
                }
            }
        }
        return 0;
    }
    
    char filename[PATH_MAX];
    strcpy(filename, last_slash + 1);
    
    if (last_slash == path_copy) {
        strcpy(path_copy, "/");
    } else {
        *last_slash = '\0';
    }
    
    if (orig_realpath(path_copy, resolved) != NULL) {
        char full_resolved[PATH_MAX];
        if (snprintf(full_resolved, sizeof(full_resolved), "%s/%s", resolved, filename) < (int)sizeof(full_resolved)) {
            DEBUG_LOG("Resolved parent path %s -> %s/%s", path, resolved, filename);
            
                for (int i = 0; i < blocked_paths_count; i++) {
                const char *blocked = blocked_paths[i];
                size_t blocked_len = strlen(blocked);
                
                if (strncmp(full_resolved, blocked, blocked_len) == 0) {
                    if (full_resolved[blocked_len] == '\0' || full_resolved[blocked_len] == '/') {
                        DEBUG_LOG("BLOCKED (parent resolved): %s -> %s (matched %s)", path, full_resolved, blocked);
                        return 1;
                    }
                }
            }
        }
    }
    
    // A new path under an unresolvable parent is caught by the plain normalization check.
    return 0;
}

/*
 * Returns 1 if the path is blocked: after normalizing . and .., then again with symlinks resolved.
 */
static int is_path_blocked(const char *path) {
    ensure_initialized();
    
    // Fail closed.
    if (init_failed) {
        DEBUG_LOG("BLOCKED (init failed): %s", path ? path : "(null)");
        return 1;
    }
    
    if (!path || blocked_paths_count == 0) return 0;
    
    char normalized[PATH_MAX];
    if (!normalize_path(path, normalized, sizeof(normalized))) {
        strncpy(normalized, path, sizeof(normalized) - 1);
        normalized[sizeof(normalized) - 1] = '\0';
    }
    
    for (int i = 0; i < blocked_paths_count; i++) {
        const char *blocked = blocked_paths[i];
        size_t blocked_len = strlen(blocked);
        
        if (strncmp(normalized, blocked, blocked_len) == 0) {
            // Only the path itself or something below it matches, not a longer sibling name.
            if (normalized[blocked_len] == '\0' || normalized[blocked_len] == '/') {
                DEBUG_LOG("BLOCKED: %s (matched %s)", path, blocked);
                return 1;
            }
        }
    }
    
    if (is_resolved_path_blocked(normalized)) {
        return 1;
    }
    
    return 0;
}

/*
 * is_path_blocked for openat()-style calls, with the path relative to a directory fd.
 */
static int is_path_blocked_at(int dirfd, const char *path) {
    if (!path) return 0;
    
    if (path[0] == '/') {
        return is_path_blocked(path);
    }
    
    if (dirfd == AT_FDCWD) {
        return is_path_blocked(path);
    }
    
    // Use the original readlink: when /proc is blocked, the intercepted one would fail on
    // /proc/self/fd/N and the path would be wrongly allowed.
    typedef ssize_t (*orig_readlink_fn)(const char *, char *, size_t);
    orig_readlink_fn orig_readlink = dlsym(RTLD_NEXT, "readlink");
    if (!orig_readlink) {
        DEBUG_LOG("ERROR: Cannot get original readlink, blocking access to %s", path);
        return 1;
    }
    
    char fd_path[PATH_MAX];
    char proc_path[64];
    snprintf(proc_path, sizeof(proc_path), "/proc/self/fd/%d", dirfd);
    
    ssize_t len = orig_readlink(proc_path, fd_path, sizeof(fd_path) - 1);
    if (len == -1) {
        // Block: allowing here would let an invalid fd bypass the check.
        DEBUG_LOG("WARNING: Cannot resolve dirfd %d, blocking access to %s", dirfd, path);
        return 1;
    }
    fd_path[len] = '\0';
    
    char full_path[PATH_MAX];
    if (snprintf(full_path, sizeof(full_path), "%s/%s", fd_path, path) >= (int)sizeof(full_path)) {
        return 1;
    }
    
    return is_path_blocked(full_path);
}

#define BLOCK_AND_RETURN(ret_val) do { \
    errno = EACCES; \
    return (ret_val); \
} while(0)

typedef int (*orig_open_fn)(const char *, int, ...);
int open(const char *pathname, int flags, ...) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    
    orig_open_fn orig = dlsym(RTLD_NEXT, "open");
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list args;
        va_start(args, flags);
        mode_t mode = va_arg(args, mode_t);
        va_end(args);
        return orig(pathname, flags, mode);
    }
    return orig(pathname, flags);
}

typedef int (*orig_open64_fn)(const char *, int, ...);
int open64(const char *pathname, int flags, ...) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    
    orig_open64_fn orig = dlsym(RTLD_NEXT, "open64");
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list args;
        va_start(args, flags);
        mode_t mode = va_arg(args, mode_t);
        va_end(args);
        return orig(pathname, flags, mode);
    }
    return orig(pathname, flags);
}

typedef int (*orig_openat_fn)(int, const char *, int, ...);
int openat(int dirfd, const char *pathname, int flags, ...) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    
    orig_openat_fn orig = dlsym(RTLD_NEXT, "openat");
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list args;
        va_start(args, flags);
        mode_t mode = va_arg(args, mode_t);
        va_end(args);
        return orig(dirfd, pathname, flags, mode);
    }
    return orig(dirfd, pathname, flags);
}

typedef int (*orig_openat64_fn)(int, const char *, int, ...);
int openat64(int dirfd, const char *pathname, int flags, ...) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    
    orig_openat64_fn orig = dlsym(RTLD_NEXT, "openat64");
    if (flags & (O_CREAT | O_TMPFILE)) {
        va_list args;
        va_start(args, flags);
        mode_t mode = va_arg(args, mode_t);
        va_end(args);
        return orig(dirfd, pathname, flags, mode);
    }
    return orig(dirfd, pathname, flags);
}

typedef int (*orig_creat_fn)(const char *, mode_t);
int creat(const char *pathname, mode_t mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_creat_fn orig = dlsym(RTLD_NEXT, "creat");
    return orig(pathname, mode);
}

typedef int (*orig_creat64_fn)(const char *, mode_t);
int creat64(const char *pathname, mode_t mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_creat64_fn orig = dlsym(RTLD_NEXT, "creat64");
    return orig(pathname, mode);
}

typedef FILE *(*orig_fopen_fn)(const char *, const char *);
FILE *fopen(const char *pathname, const char *mode) {
    if (is_path_blocked(pathname)) {
        errno = EACCES;
        return NULL;
    }
    orig_fopen_fn orig = dlsym(RTLD_NEXT, "fopen");
    return orig(pathname, mode);
}

typedef FILE *(*orig_fopen64_fn)(const char *, const char *);
FILE *fopen64(const char *pathname, const char *mode) {
    if (is_path_blocked(pathname)) {
        errno = EACCES;
        return NULL;
    }
    orig_fopen64_fn orig = dlsym(RTLD_NEXT, "fopen64");
    return orig(pathname, mode);
}

typedef FILE *(*orig_freopen_fn)(const char *, const char *, FILE *);
FILE *freopen(const char *pathname, const char *mode, FILE *stream) {
    if (pathname && is_path_blocked(pathname)) {
        errno = EACCES;
        return NULL;
    }
    orig_freopen_fn orig = dlsym(RTLD_NEXT, "freopen");
    return orig(pathname, mode, stream);
}

typedef FILE *(*orig_freopen64_fn)(const char *, const char *, FILE *);
FILE *freopen64(const char *pathname, const char *mode, FILE *stream) {
    if (pathname && is_path_blocked(pathname)) {
        errno = EACCES;
        return NULL;
    }
    orig_freopen64_fn orig = dlsym(RTLD_NEXT, "freopen64");
    return orig(pathname, mode, stream);
}

typedef int (*orig_stat_fn)(const char *, struct stat *);
int stat(const char *pathname, struct stat *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_stat_fn orig = dlsym(RTLD_NEXT, "stat");
    return orig(pathname, statbuf);
}

typedef int (*orig_stat64_fn)(const char *, struct stat64 *);
int stat64(const char *pathname, struct stat64 *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_stat64_fn orig = dlsym(RTLD_NEXT, "stat64");
    return orig(pathname, statbuf);
}

typedef int (*orig_lstat_fn)(const char *, struct stat *);
int lstat(const char *pathname, struct stat *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_lstat_fn orig = dlsym(RTLD_NEXT, "lstat");
    return orig(pathname, statbuf);
}

typedef int (*orig_lstat64_fn)(const char *, struct stat64 *);
int lstat64(const char *pathname, struct stat64 *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_lstat64_fn orig = dlsym(RTLD_NEXT, "lstat64");
    return orig(pathname, statbuf);
}

typedef int (*orig_fstatat_fn)(int, const char *, struct stat *, int);
int fstatat(int dirfd, const char *pathname, struct stat *statbuf, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_fstatat_fn orig = dlsym(RTLD_NEXT, "fstatat");
    return orig(dirfd, pathname, statbuf, flags);
}

typedef int (*orig_fstatat64_fn)(int, const char *, struct stat64 *, int);
int fstatat64(int dirfd, const char *pathname, struct stat64 *statbuf, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_fstatat64_fn orig = dlsym(RTLD_NEXT, "fstatat64");
    return orig(dirfd, pathname, statbuf, flags);
}

typedef int (*orig___xstat_fn)(int, const char *, struct stat *);
int __xstat(int ver, const char *pathname, struct stat *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig___xstat_fn orig = dlsym(RTLD_NEXT, "__xstat");
    return orig(ver, pathname, statbuf);
}

typedef int (*orig___xstat64_fn)(int, const char *, struct stat64 *);
int __xstat64(int ver, const char *pathname, struct stat64 *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig___xstat64_fn orig = dlsym(RTLD_NEXT, "__xstat64");
    return orig(ver, pathname, statbuf);
}

typedef int (*orig___lxstat_fn)(int, const char *, struct stat *);
int __lxstat(int ver, const char *pathname, struct stat *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig___lxstat_fn orig = dlsym(RTLD_NEXT, "__lxstat");
    return orig(ver, pathname, statbuf);
}

typedef int (*orig___lxstat64_fn)(int, const char *, struct stat64 *);
int __lxstat64(int ver, const char *pathname, struct stat64 *statbuf) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig___lxstat64_fn orig = dlsym(RTLD_NEXT, "__lxstat64");
    return orig(ver, pathname, statbuf);
}

typedef int (*orig___fxstatat_fn)(int, int, const char *, struct stat *, int);
int __fxstatat(int ver, int dirfd, const char *pathname, struct stat *statbuf, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig___fxstatat_fn orig = dlsym(RTLD_NEXT, "__fxstatat");
    return orig(ver, dirfd, pathname, statbuf, flags);
}

typedef int (*orig___fxstatat64_fn)(int, int, const char *, struct stat64 *, int);
int __fxstatat64(int ver, int dirfd, const char *pathname, struct stat64 *statbuf, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig___fxstatat64_fn orig = dlsym(RTLD_NEXT, "__fxstatat64");
    return orig(ver, dirfd, pathname, statbuf, flags);
}

typedef int (*orig_statx_fn)(int, const char *, int, unsigned int, struct statx *);
int statx(int dirfd, const char *pathname, int flags, unsigned int mask, struct statx *statxbuf) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_statx_fn orig = dlsym(RTLD_NEXT, "statx");
    return orig(dirfd, pathname, flags, mask, statxbuf);
}

typedef int (*orig_access_fn)(const char *, int);
int access(const char *pathname, int mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_access_fn orig = dlsym(RTLD_NEXT, "access");
    return orig(pathname, mode);
}

typedef int (*orig_faccessat_fn)(int, const char *, int, int);
int faccessat(int dirfd, const char *pathname, int mode, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_faccessat_fn orig = dlsym(RTLD_NEXT, "faccessat");
    return orig(dirfd, pathname, mode, flags);
}

typedef int (*orig_euidaccess_fn)(const char *, int);
int euidaccess(const char *pathname, int mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_euidaccess_fn orig = dlsym(RTLD_NEXT, "euidaccess");
    return orig(pathname, mode);
}

typedef int (*orig_eaccess_fn)(const char *, int);
int eaccess(const char *pathname, int mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_eaccess_fn orig = dlsym(RTLD_NEXT, "eaccess");
    return orig(pathname, mode);
}

typedef DIR *(*orig_opendir_fn)(const char *);
DIR *opendir(const char *name) {
    if (is_path_blocked(name)) {
        errno = EACCES;
        return NULL;
    }
    orig_opendir_fn orig = dlsym(RTLD_NEXT, "opendir");
    return orig(name);
}

typedef int (*orig_chdir_fn)(const char *);
int chdir(const char *path) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_chdir_fn orig = dlsym(RTLD_NEXT, "chdir");
    return orig(path);
}

typedef int (*orig_fchdir_fn)(int);
/* fchdir takes an fd that had to be opened first, which is already checked, so it is allowed. */

typedef int (*orig_mkdir_fn)(const char *, mode_t);
int mkdir(const char *pathname, mode_t mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_mkdir_fn orig = dlsym(RTLD_NEXT, "mkdir");
    return orig(pathname, mode);
}

typedef int (*orig_mkdirat_fn)(int, const char *, mode_t);
int mkdirat(int dirfd, const char *pathname, mode_t mode) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_mkdirat_fn orig = dlsym(RTLD_NEXT, "mkdirat");
    return orig(dirfd, pathname, mode);
}

typedef int (*orig_rmdir_fn)(const char *);
int rmdir(const char *pathname) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_rmdir_fn orig = dlsym(RTLD_NEXT, "rmdir");
    return orig(pathname);
}

typedef int (*orig_unlink_fn)(const char *);
int unlink(const char *pathname) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_unlink_fn orig = dlsym(RTLD_NEXT, "unlink");
    return orig(pathname);
}

typedef int (*orig_unlinkat_fn)(int, const char *, int);
int unlinkat(int dirfd, const char *pathname, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_unlinkat_fn orig = dlsym(RTLD_NEXT, "unlinkat");
    return orig(dirfd, pathname, flags);
}

typedef int (*orig_rename_fn)(const char *, const char *);
int rename(const char *oldpath, const char *newpath) {
    if (is_path_blocked(oldpath) || is_path_blocked(newpath)) BLOCK_AND_RETURN(-1);
    orig_rename_fn orig = dlsym(RTLD_NEXT, "rename");
    return orig(oldpath, newpath);
}

typedef int (*orig_renameat_fn)(int, const char *, int, const char *);
int renameat(int olddirfd, const char *oldpath, int newdirfd, const char *newpath) {
    if (is_path_blocked_at(olddirfd, oldpath) || is_path_blocked_at(newdirfd, newpath)) 
        BLOCK_AND_RETURN(-1);
    orig_renameat_fn orig = dlsym(RTLD_NEXT, "renameat");
    return orig(olddirfd, oldpath, newdirfd, newpath);
}

typedef int (*orig_renameat2_fn)(int, const char *, int, const char *, unsigned int);
int renameat2(int olddirfd, const char *oldpath, int newdirfd, const char *newpath, unsigned int flags) {
    if (is_path_blocked_at(olddirfd, oldpath) || is_path_blocked_at(newdirfd, newpath)) 
        BLOCK_AND_RETURN(-1);
    orig_renameat2_fn orig = dlsym(RTLD_NEXT, "renameat2");
    return orig(olddirfd, oldpath, newdirfd, newpath, flags);
}

typedef int (*orig_link_fn)(const char *, const char *);
int link(const char *oldpath, const char *newpath) {
    if (is_path_blocked(oldpath) || is_path_blocked(newpath)) BLOCK_AND_RETURN(-1);
    orig_link_fn orig = dlsym(RTLD_NEXT, "link");
    return orig(oldpath, newpath);
}

typedef int (*orig_linkat_fn)(int, const char *, int, const char *, int);
int linkat(int olddirfd, const char *oldpath, int newdirfd, const char *newpath, int flags) {
    if (is_path_blocked_at(olddirfd, oldpath) || is_path_blocked_at(newdirfd, newpath)) 
        BLOCK_AND_RETURN(-1);
    orig_linkat_fn orig = dlsym(RTLD_NEXT, "linkat");
    return orig(olddirfd, oldpath, newdirfd, newpath, flags);
}

/*
 * Whether a symlink target would resolve to a blocked path. A relative target is resolved against the
 * directory holding the symlink, not the cwd, so symlink("link1/app", "/filesystem/link2") is checked as
 * /filesystem/link1/app, which a link1 -> / chain leads to /app.
 */
static int is_symlink_target_blocked(const char *target, const char *linkpath) {
    if (!target) return 0;
    
    if (target[0] == '/') {
        return is_path_blocked(target);
    }
    
    char linkpath_copy[PATH_MAX];
    if (strlen(linkpath) >= sizeof(linkpath_copy)) {
        return 1;
    }
    strcpy(linkpath_copy, linkpath);
    
    char *last_slash = strrchr(linkpath_copy, '/');
    char linkdir[PATH_MAX];
    
    if (last_slash == NULL) {
        if (!getcwd(linkdir, sizeof(linkdir))) {
            return 1;
        }
    } else if (last_slash == linkpath_copy) {
        strcpy(linkdir, "/");
    } else {
        *last_slash = '\0';
        strcpy(linkdir, linkpath_copy);
    }
    
    char full_target[PATH_MAX];
    if (snprintf(full_target, sizeof(full_target), "%s/%s", linkdir, target) >= (int)sizeof(full_target)) {
        return 1;
    }
    
    DEBUG_LOG("Checking symlink target: %s relative to %s -> %s", target, linkdir, full_target);
    
    return is_path_blocked(full_target);
}

typedef int (*orig_symlink_fn)(const char *, const char *);
int symlink(const char *target, const char *linkpath) {
    if (is_path_blocked(linkpath)) BLOCK_AND_RETURN(-1);
    
    if (is_symlink_target_blocked(target, linkpath)) BLOCK_AND_RETURN(-1);
    
    orig_symlink_fn orig = dlsym(RTLD_NEXT, "symlink");
    return orig(target, linkpath);
}

typedef int (*orig_symlinkat_fn)(const char *, int, const char *);
int symlinkat(const char *target, int newdirfd, const char *linkpath) {
    if (is_path_blocked_at(newdirfd, linkpath)) BLOCK_AND_RETURN(-1);
    
    if (target && target[0] == '/') {
        if (is_path_blocked(target)) BLOCK_AND_RETURN(-1);
    } else if (target) {
        char full_linkpath[PATH_MAX];
        
        if (linkpath && linkpath[0] == '/') {
            if (strlen(linkpath) < sizeof(full_linkpath)) {
                strcpy(full_linkpath, linkpath);
                if (is_symlink_target_blocked(target, full_linkpath)) BLOCK_AND_RETURN(-1);
            }
        } else if (newdirfd == AT_FDCWD) {
            char cwd[PATH_MAX];
            if (getcwd(cwd, sizeof(cwd)) && linkpath) {
                if (snprintf(full_linkpath, sizeof(full_linkpath), "%s/%s", cwd, linkpath) < (int)sizeof(full_linkpath)) {
                    if (is_symlink_target_blocked(target, full_linkpath)) BLOCK_AND_RETURN(-1);
                }
            }
        } else {
            /* Relative to dirfd. Fail closed as in is_path_blocked_at: an unresolvable dirfd blocks. */
            typedef ssize_t (*orig_readlink_fn)(const char *, char *, size_t);
            orig_readlink_fn orig_readlink = dlsym(RTLD_NEXT, "readlink");
            if (!orig_readlink) {
                DEBUG_LOG("ERROR: Cannot get original readlink for symlinkat, blocking");
                BLOCK_AND_RETURN(-1);
            }
            char fd_path[PATH_MAX];
            char proc_path[64];
            snprintf(proc_path, sizeof(proc_path), "/proc/self/fd/%d", newdirfd);
            ssize_t len = orig_readlink(proc_path, fd_path, sizeof(fd_path) - 1);
            if (len <= 0) {
                DEBUG_LOG("WARNING: Cannot resolve dirfd %d for symlinkat, blocking", newdirfd);
                BLOCK_AND_RETURN(-1);
            }
            fd_path[len] = '\0';
            if (linkpath && snprintf(full_linkpath, sizeof(full_linkpath), "%s/%s", fd_path, linkpath) < (int)sizeof(full_linkpath)) {
                if (is_symlink_target_blocked(target, full_linkpath)) BLOCK_AND_RETURN(-1);
            }
        }
    }
    
    orig_symlinkat_fn orig = dlsym(RTLD_NEXT, "symlinkat");
    return orig(target, newdirfd, linkpath);
}

typedef ssize_t (*orig_readlink_fn)(const char *, char *, size_t);
ssize_t readlink(const char *pathname, char *buf, size_t bufsiz) {
    if (is_path_blocked(pathname)) {
        errno = EACCES;
        return -1;
    }
    orig_readlink_fn orig = dlsym(RTLD_NEXT, "readlink");
    return orig(pathname, buf, bufsiz);
}

typedef ssize_t (*orig_readlinkat_fn)(int, const char *, char *, size_t);
ssize_t readlinkat(int dirfd, const char *pathname, char *buf, size_t bufsiz) {
    if (is_path_blocked_at(dirfd, pathname)) {
        errno = EACCES;
        return -1;
    }
    orig_readlinkat_fn orig = dlsym(RTLD_NEXT, "readlinkat");
    return orig(dirfd, pathname, buf, bufsiz);
}

typedef int (*orig_chmod_fn)(const char *, mode_t);
int chmod(const char *pathname, mode_t mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_chmod_fn orig = dlsym(RTLD_NEXT, "chmod");
    return orig(pathname, mode);
}

typedef int (*orig_fchmodat_fn)(int, const char *, mode_t, int);
int fchmodat(int dirfd, const char *pathname, mode_t mode, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_fchmodat_fn orig = dlsym(RTLD_NEXT, "fchmodat");
    return orig(dirfd, pathname, mode, flags);
}

typedef int (*orig_chown_fn)(const char *, uid_t, gid_t);
int chown(const char *pathname, uid_t owner, gid_t group) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_chown_fn orig = dlsym(RTLD_NEXT, "chown");
    return orig(pathname, owner, group);
}

typedef int (*orig_lchown_fn)(const char *, uid_t, gid_t);
int lchown(const char *pathname, uid_t owner, gid_t group) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_lchown_fn orig = dlsym(RTLD_NEXT, "lchown");
    return orig(pathname, owner, group);
}

typedef int (*orig_fchownat_fn)(int, const char *, uid_t, gid_t, int);
int fchownat(int dirfd, const char *pathname, uid_t owner, gid_t group, int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_fchownat_fn orig = dlsym(RTLD_NEXT, "fchownat");
    return orig(dirfd, pathname, owner, group, flags);
}

typedef int (*orig_truncate_fn)(const char *, off_t);
int truncate(const char *path, off_t length) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_truncate_fn orig = dlsym(RTLD_NEXT, "truncate");
    return orig(path, length);
}

typedef int (*orig_truncate64_fn)(const char *, off64_t);
int truncate64(const char *path, off64_t length) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_truncate64_fn orig = dlsym(RTLD_NEXT, "truncate64");
    return orig(path, length);
}

typedef ssize_t (*orig_getxattr_fn)(const char *, const char *, void *, size_t);
ssize_t getxattr(const char *path, const char *name, void *value, size_t size) {
    if (is_path_blocked(path)) {
        errno = EACCES;
        return -1;
    }
    orig_getxattr_fn orig = dlsym(RTLD_NEXT, "getxattr");
    return orig(path, name, value, size);
}

typedef ssize_t (*orig_lgetxattr_fn)(const char *, const char *, void *, size_t);
ssize_t lgetxattr(const char *path, const char *name, void *value, size_t size) {
    if (is_path_blocked(path)) {
        errno = EACCES;
        return -1;
    }
    orig_lgetxattr_fn orig = dlsym(RTLD_NEXT, "lgetxattr");
    return orig(path, name, value, size);
}

typedef int (*orig_setxattr_fn)(const char *, const char *, const void *, size_t, int);
int setxattr(const char *path, const char *name, const void *value, size_t size, int flags) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_setxattr_fn orig = dlsym(RTLD_NEXT, "setxattr");
    return orig(path, name, value, size, flags);
}

typedef int (*orig_lsetxattr_fn)(const char *, const char *, const void *, size_t, int);
int lsetxattr(const char *path, const char *name, const void *value, size_t size, int flags) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_lsetxattr_fn orig = dlsym(RTLD_NEXT, "lsetxattr");
    return orig(path, name, value, size, flags);
}

typedef int (*orig_removexattr_fn)(const char *, const char *);
int removexattr(const char *path, const char *name) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_removexattr_fn orig = dlsym(RTLD_NEXT, "removexattr");
    return orig(path, name);
}

typedef int (*orig_lremovexattr_fn)(const char *, const char *);
int lremovexattr(const char *path, const char *name) {
    if (is_path_blocked(path)) BLOCK_AND_RETURN(-1);
    orig_lremovexattr_fn orig = dlsym(RTLD_NEXT, "lremovexattr");
    return orig(path, name);
}

typedef ssize_t (*orig_listxattr_fn)(const char *, char *, size_t);
ssize_t listxattr(const char *path, char *list, size_t size) {
    if (is_path_blocked(path)) {
        errno = EACCES;
        return -1;
    }
    orig_listxattr_fn orig = dlsym(RTLD_NEXT, "listxattr");
    return orig(path, list, size);
}

typedef ssize_t (*orig_llistxattr_fn)(const char *, char *, size_t);
ssize_t llistxattr(const char *path, char *list, size_t size) {
    if (is_path_blocked(path)) {
        errno = EACCES;
        return -1;
    }
    orig_llistxattr_fn orig = dlsym(RTLD_NEXT, "llistxattr");
    return orig(path, list, size);
}

typedef char *(*orig_realpath_fn)(const char *, char *);
char *realpath(const char *path, char *resolved_path) {
    orig_realpath_fn orig = dlsym(RTLD_NEXT, "realpath");
    char *result = orig(path, resolved_path);
    
    if (result && is_path_blocked(result)) {
        /* Free the buffer realpath allocated; a caller-supplied one is not ours. */
        if (resolved_path == NULL) {
            free(result);
        }
        errno = EACCES;
        return NULL;
    }
    return result;
}

typedef char *(*orig_canonicalize_file_name_fn)(const char *);
char *canonicalize_file_name(const char *path) {
    orig_canonicalize_file_name_fn orig = dlsym(RTLD_NEXT, "canonicalize_file_name");
    char *result = orig(path);
    
    if (result && is_path_blocked(result)) {
        free(result);
        errno = EACCES;
        return NULL;
    }
    return result;
}

/*
 * Every way to start a program goes through here, so the new program gets this library and the list
 * read at load, whatever environment the caller passed (`env -u LD_PRELOAD`, `env -i`,
 * `SANDBOX_BLOCKED_PATHS=/x cmd`, subprocess with env={}, os.posix_spawn, os.system after unsetenv).
 * glibc's execv, execvp, execl*, posix_spawnp, system and popen reach the kernel through
 * glibc-internal calls that skip execve below, so each is wrapped on its own.
 *
 * Before a program starts, the file the kernel will load is checked, and so is every file the
 * kernel loads on the way (a "#!" interpreter, an ELF program loader). Each must be readable, and
 * each ELF must either be dynamically linked through the system loader or be that loader. A static
 * program, or one with its own loader, would never load this library, so it is refused.
 *
 * These wrappers can run in a vfork child, so they do not allocate: the new environment array lives
 * on the stack, and its two sandbox entries were built at load.
 */

static int exec_env_ready(void) {
    ensure_initialized();
    return !init_failed && preload_entry && blocked_entry;
}

/* Variables the caller may not pass on: our own two, and the loader settings that can keep the
 * preload from loading. GLIBC_TUNABLES=glibc.rtld.enable_secure=1 makes the loader ignore a preload
 * path with a slash; an LD_AUDIT library can drop the preload from its object search. */
static const char *const STRIPPED_KEYS[] = {
    PRELOAD_KEY, BLOCKED_KEY, CLOCK_KEY, "GLIBC_TUNABLES=", "LD_AUDIT=", NULL,
};

static int is_stripped_entry(const char *entry) {
    for (int i = 0; STRIPPED_KEYS[i]; i++) {
        if (strncmp(entry, STRIPPED_KEYS[i], strlen(STRIPPED_KEYS[i])) == 0) return 1;
    }
    return 0;
}

static size_t env_count(char *const envp[]) {
    size_t n = 0;
    if (envp) while (envp[n]) n++;
    return n;
}

/* Copy envp into out (room for env_count(envp) + 5), dropping the stripped entries and adding ours. */
static char **fill_sandbox_env(char **out, char *const envp[]) {
    size_t j = 0;
    int has_zone = 0;
    if (envp) {
        for (size_t i = 0; envp[i]; i++) {
            if (is_stripped_entry(envp[i])) continue;
            if (strncmp(envp[i], "TZ=", 3) == 0) has_zone = 1;
            out[j++] = envp[i];
        }
    }
    out[j++] = preload_entry;
    out[j++] = blocked_entry;
    if (clock_entry) out[j++] = clock_entry;
    /* A zone the child sets for itself is kept: `TZ=UTC date` asks for UTC on purpose. */
    if (zone_entry && !has_zone) out[j++] = zone_entry;
    out[j] = NULL;
    return out;
}

/* Declares `name`, a sandboxed copy of `envp`, on the caller's stack (or the heap for a huge one). */
#define SANDBOX_ENV(name, envp, fail) \
    size_t name##_n = env_count(envp); \
    char **name = (name##_n < 8192) ? alloca((name##_n + 5) * sizeof(char *)) \
                                    : malloc((name##_n + 5) * sizeof(char *)); \
    if (!name) { errno = ENOMEM; return (fail); } \
    fill_sandbox_env(name, envp)

static void say_refused(const char *what, const char *why) {
    static const char a[] = "sandbox: ";
    (void)!write(2, a, sizeof(a) - 1);
    (void)!write(2, what, strlen(what));
    (void)!write(2, why, strlen(why));
}

typedef int (*orig_openat_fn)(int, const char *, int, ...);

static int same_file_as(int fd, const char *path) {
    struct stat a, b;
    orig_openat_fn orig_openat = dlsym(RTLD_NEXT, "openat");
    if (!path || !path[0] || !orig_openat || fstat(fd, &a) != 0) return 0;
    int other = orig_openat(AT_FDCWD, path, O_RDONLY | O_CLOEXEC);
    if (other < 0) return 0;
    int r = fstat(other, &b) == 0 && a.st_dev == b.st_dev && a.st_ino == b.st_ino;
    close(other);
    return r;
}

#define MAX_EXEC_CHAIN 5  /* the kernel itself stops at 4 nested interpreters */

static int check_program_at(int dirfd, const char *path, int at_flags, int depth, char *const argv[]);
static int check_loader_args(char *const argv[]);

/* Read the ELF headers of fd. Sets *interp (into buf) when there is a PT_INTERP, and *audit when the
 * dynamic section names audit libraries (DT_AUDIT, DT_DEPAUDIT). glibc loads those from the program
 * before LD_PRELOAD, and an auditor can drop the preload, like LD_AUDIT. glibc reads both tags from
 * the program only, never from its libraries (the linker copies a library's DT_AUDIT into the
 * program's DT_DEPAUDIT), so the program is the one file to read.
 * The dynamic section is read where the loader reads it: at PT_DYNAMIC's p_vaddr, mapped to the file
 * through the PT_LOAD segments, entry by entry until DT_NULL. PT_DYNAMIC's own p_offset and p_filesz
 * are not used: the loader ignores them, so a program could point them at a decoy table. Every
 * PT_DYNAMIC is read (the loader takes the last one).
 * The loaders (the kernel for a program started directly, ld.so for one it is asked to load) map each
 * PT_LOAD at page granularity with MAP_FIXED, so a later segment replaces whole pages of an earlier
 * one, bytes outside its own p_vaddr..p_memsz included. Rather than model that, a program whose
 * PT_LOAD segments share a page is refused: no linker emits one, since a page has one protection.
 * With no shared page, each address the walk reads lies in at most one segment's pages, and an
 * address outside that segment's exact range counts as unmapped (fail closed).
 * Returns 0 on success, -1 when the headers cannot be read (fail closed), -2 when two PT_LOAD
 * segments share a page. */
#define MAX_DYN_ENTRIES 4096
/* The kernel refuses a program header table over 64 KiB; past that, the pairwise check below would
 * only spin. */
#define MAX_PHDR_TABLE 65536

/* The pages [*lo, *hi) the loaders map for a PT_LOAD: from p_vaddr rounded down to the end of its
 * file or memory part, whichever is larger, rounded up. Returns -1 when that wraps around. */
static int load_pages(uint64_t vaddr, uint64_t filesz, uint64_t memsz, uint64_t pagesz,
                      uint64_t *lo, uint64_t *hi) {
    uint64_t size = filesz > memsz ? filesz : memsz;
    if (size > UINT64_MAX - pagesz || vaddr > UINT64_MAX - pagesz - size) return -1;
    *lo = vaddr & ~(pagesz - 1);
    *hi = (vaddr + size + pagesz - 1) & ~(pagesz - 1);
    return 0;
}

#define INSPECT_ELF(EH, PH, DYN) do { \
    EH eh; \
    if (pread(fd, &eh, sizeof(eh), 0) != (ssize_t)sizeof(eh)) return -1; \
    if (eh.e_type != ET_EXEC && eh.e_type != ET_DYN) return -1; \
    if (eh.e_phnum > 0 && eh.e_phentsize < sizeof(PH)) return -1; \
    if ((size_t)eh.e_phnum * eh.e_phentsize > MAX_PHDR_TABLE) return -1; \
    long page_size = sysconf(_SC_PAGESIZE); \
    if (page_size <= 0 || (page_size & (page_size - 1)) != 0) return -1; \
    for (int i = 0; i < eh.e_phnum; i++) { /* no two PT_LOADs may share a page */ \
        PH a; \
        uint64_t a_lo, a_hi; \
        if (pread(fd, &a, sizeof(a), eh.e_phoff + (off_t)i * eh.e_phentsize) != (ssize_t)sizeof(a)) return -1; \
        if (a.p_type != PT_LOAD) continue; \
        if (load_pages(a.p_vaddr, a.p_filesz, a.p_memsz, (uint64_t)page_size, &a_lo, &a_hi) != 0) return -1; \
        for (int j = 0; j < i; j++) { \
            PH b; \
            uint64_t b_lo, b_hi; \
            if (pread(fd, &b, sizeof(b), eh.e_phoff + (off_t)j * eh.e_phentsize) != (ssize_t)sizeof(b)) return -1; \
            if (b.p_type != PT_LOAD) continue; \
            if (load_pages(b.p_vaddr, b.p_filesz, b.p_memsz, (uint64_t)page_size, &b_lo, &b_hi) != 0) return -1; \
            if (a_lo < b_hi && b_lo < a_hi) return -2; \
        } \
    } \
    for (int i = 0; i < eh.e_phnum; i++) { \
        PH ph; \
        if (pread(fd, &ph, sizeof(ph), eh.e_phoff + (off_t)i * eh.e_phentsize) != (ssize_t)sizeof(ph)) return -1; \
        if (ph.p_type != PT_INTERP || *interp) continue; \
        if (ph.p_filesz == 0 || ph.p_filesz >= buf_size) return -1; \
        if (pread(fd, buf, ph.p_filesz, ph.p_offset) != (ssize_t)ph.p_filesz) return -1; \
        buf[ph.p_filesz] = '\0'; \
        *interp = buf; \
    } \
    for (int i = 0; i < eh.e_phnum; i++) { \
        PH dyn; \
        if (pread(fd, &dyn, sizeof(dyn), eh.e_phoff + (off_t)i * eh.e_phentsize) != (ssize_t)sizeof(dyn)) return -1; \
        if (dyn.p_type != PT_DYNAMIC) continue; \
        for (size_t k = 0;; k++) { \
            if (k >= MAX_DYN_ENTRIES) return -1; \
            uint64_t addr = (uint64_t)dyn.p_vaddr + (uint64_t)k * sizeof(DYN); \
            int where = 0; /* 0: not mapped, 1: in the file, 2: in the zero-filled tail */ \
            off_t off = 0; \
            for (int j = 0; j < eh.e_phnum; j++) { /* at most one segment holds addr */ \
                PH load; \
                if (pread(fd, &load, sizeof(load), eh.e_phoff + (off_t)j * eh.e_phentsize) != (ssize_t)sizeof(load)) return -1; \
                if (load.p_type != PT_LOAD || addr < (uint64_t)load.p_vaddr) continue; \
                uint64_t into = addr - (uint64_t)load.p_vaddr; \
                if (into >= (uint64_t)load.p_memsz) continue; \
                where = 0; /* straddling the end of the file part counts as unmapped */ \
                if (into + sizeof(DYN) <= (uint64_t)load.p_filesz) { \
                    where = 1; \
                    off = (off_t)((uint64_t)load.p_offset + into); \
                } else if (into >= (uint64_t)load.p_filesz && into + sizeof(DYN) <= (uint64_t)load.p_memsz) { \
                    where = 2; \
                } \
            } \
            if (where == 0) return -1; \
            if (where == 2) break; /* zero-filled memory reads as DT_NULL */ \
            DYN d; \
            if (pread(fd, &d, sizeof(d), off) != (ssize_t)sizeof(d)) return -1; \
            if (d.d_tag == DT_NULL) break; \
            if (d.d_tag == DT_AUDIT || d.d_tag == DT_DEPAUDIT) *audit = 1; \
        } \
    } \
    return 0; \
} while (0)

static int elf_inspect(int fd, int elf_class, char *buf, size_t buf_size, const char **interp, int *audit) {
    *interp = NULL;
    *audit = 0;
    if (elf_class == ELFCLASS64) INSPECT_ELF(Elf64_Ehdr, Elf64_Phdr, Elf64_Dyn);
    if (elf_class == ELFCLASS32) INSPECT_ELF(Elf32_Ehdr, Elf32_Phdr, Elf32_Dyn);
    return -1;
}

/* Check the program open on fd (named `what` in messages). Returns 0 if it may start, or -1 with
 * errno set and a message printed. */
static int check_program_fd(int fd, const char *what, int depth, char *const argv[]) {
    unsigned char head[256];
    ssize_t got = pread(fd, head, sizeof(head) - 1, 0);
    if (got < 0) {
        say_refused(what, " cannot be read, so it cannot be checked\n");
        errno = EACCES;
        return -1;
    }
    if (got >= 2 && head[0] == '#' && head[1] == '!') {
        /* The kernel starts the interpreter named on the first line. Check it the same way. */
        head[got] = '\0';
        char *p = (char *)head + 2;
        while (*p == ' ' || *p == '\t') p++;
        char *end = p;
        while (*end && *end != ' ' && *end != '\t' && *end != '\n') end++;
        *end = '\0';
        if (!*p) return 0;  /* the kernel refuses an empty interpreter itself */
        if (depth + 1 >= MAX_EXEC_CHAIN) {
            say_refused(what, " starts too many nested interpreters\n");
            errno = ELOOP;
            return -1;
        }
        if (is_path_blocked(p)) {
            errno = EACCES;
            return -1;
        }
        return check_program_at(AT_FDCWD, p, 0, depth + 1, NULL);
    }
    if (got < SELFMAG || memcmp(head, ELFMAG, SELFMAG) != 0) {
        return 0;  /* not a format the kernel starts by itself: it answers ENOEXEC */
    }
    if (got < EI_NIDENT) {
        say_refused(what, " cannot be read, so it cannot be checked\n");
        errno = EACCES;
        return -1;
    }
    char interp_buf[PATH_MAX];
    const char *interp;
    int audit;
    int inspected = elf_inspect(fd, head[EI_CLASS], interp_buf, sizeof(interp_buf), &interp, &audit);
    if (inspected == -2) {
        say_refused(what, " maps one memory page from two of its segments; it cannot run here\n");
        errno = EACCES;
        return -1;
    }
    if (inspected != 0) {
        say_refused(what, " cannot be read, so it cannot be checked\n");
        errno = EACCES;
        return -1;
    }
    if (audit) {
        say_refused(what, " names its own audit library (linked with --audit); it cannot run here\n");
        errno = EACCES;
        return -1;
    }
    if (!interp) {
        /* No loader: a static program, which never loads this library. Only the loader may start,
         * and then the program it is asked to load is checked too. */
        if (same_file_as(fd, loader_path)) {
            if (depth == 0) return check_loader_args(argv);
            /* "#!/lib64/ld-linux-x86-64.so.2 ./static" would load ./static: no script may name it. */
            say_refused(what, " names the program loader as its interpreter; it cannot run here\n");
            errno = EACCES;
            return -1;
        }
        say_refused(what, " is statically linked; only dynamically linked programs can run here\n");
        errno = EACCES;
        return -1;
    }
    /* The kernel loads the named loader. It must be the system loader, which honours LD_PRELOAD. */
    if (is_path_blocked(interp)) {
        errno = EACCES;
        return -1;
    }
    int ok = 0;
    orig_openat_fn orig_openat = dlsym(RTLD_NEXT, "openat");
    int ifd = orig_openat ? orig_openat(AT_FDCWD, interp, O_RDONLY | O_CLOEXEC) : -1;
    if (ifd >= 0) {
        ok = same_file_as(ifd, loader_path);
        close(ifd);
    }
    if (!ok) {
        say_refused(what, " uses a program loader other than the system one; it cannot run here\n");
        errno = EACCES;
        return -1;
    }
    return 0;
}

/* Open dirfd/path and check it. A path that cannot be opened is refused (fail closed): the kernel
 * could still start a file it cannot read. ENOENT and ENOTDIR keep their errno and say nothing, so a
 * missing command still reads "not found". */
static int check_program_at(int dirfd, const char *path, int at_flags, int depth, char *const argv[]) {
    orig_openat_fn orig_openat = dlsym(RTLD_NEXT, "openat");
    if (!path || !orig_openat) {
        errno = EACCES;
        return -1;
    }
    int fd;
    if (path[0] == '\0' && (at_flags & AT_EMPTY_PATH)) {
        fd = fcntl(dirfd, F_DUPFD_CLOEXEC, 0);
    } else {
        fd = orig_openat(dirfd, path, O_RDONLY | O_CLOEXEC);
    }
    if (fd < 0) {
        int err = errno;
        if (err != ENOENT && err != ENOTDIR) {
            say_refused(path[0] ? path : "program", " cannot be opened, so it cannot be checked\n");
            err = (err == ELOOP || err == ENAMETOOLONG) ? err : EACCES;
        }
        errno = err;
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        errno = EACCES;  /* what the kernel answers for a directory or device; nothing to say */
        return -1;
    }
    int r = check_program_fd(fd, path[0] ? path : "program", depth, argv);
    int err = errno;
    close(fd);
    errno = err;
    return r;
}

/* The loader started directly ("ld.so [options] program args") loads `program` itself, ignoring the
 * program's own loader entry, so a static program run this way would run without this library.
 * Check that program, and refuse --audit, whose library can drop the preload. */
static int check_loader_args(char *const argv[]) {
    static const char *const takes_value[] = {
        "--library-path", "--inhibit-rpath", "--preload", "--argv0",
        "--glibc-hwcaps-prepend", "--glibc-hwcaps-mask", NULL,
    };
    if (!argv || !argv[0]) return 0;
    int i = 1;
    while (argv[i] && strncmp(argv[i], "--", 2) == 0) {
        if (strcmp(argv[i], "--audit") == 0 || strncmp(argv[i], "--audit=", 8) == 0) {
            say_refused("the program loader", " --audit cannot be used here\n");
            errno = EACCES;
            return -1;
        }
        int has_value = 0;
        for (int k = 0; takes_value[k]; k++) {
            if (strcmp(argv[i], takes_value[k]) == 0) has_value = 1;
        }
        i += has_value ? 2 : 1;
        if (has_value && !argv[i - 1]) return 0;
    }
    if (!argv[i]) return 0;  /* the loader prints its usage */

    const char *program = argv[i];
    orig_openat_fn orig_openat = dlsym(RTLD_NEXT, "openat");
    if (is_path_blocked(program)) {
        errno = EACCES;
        return -1;
    }
    int fd = orig_openat ? orig_openat(AT_FDCWD, program, O_RDONLY | O_CLOEXEC) : -1;
    if (fd < 0) return 0;  /* the loader cannot open it either, and says so */
    unsigned char head[EI_NIDENT];
    char interp_buf[PATH_MAX];
    const char *interp = NULL;
    int audit = 0;
    int refuse = 0;
    ssize_t got = pread(fd, head, sizeof(head), 0);
    if (got == (ssize_t)sizeof(head) && memcmp(head, ELFMAG, SELFMAG) == 0) {
        int inspected = elf_inspect(fd, head[EI_CLASS], interp_buf, sizeof(interp_buf), &interp, &audit);
        refuse = inspected == -2 ? 2 : inspected != 0 || !interp;
    } else if (got < 0) {
        refuse = 1;
    }
    close(fd);
    if (refuse == 2) {
        say_refused(program, " maps one memory page from two of its segments; it cannot run here\n");
        errno = EACCES;
        return -1;
    }
    if (refuse) {
        say_refused(program, " is statically linked; only dynamically linked programs can run here\n");
        errno = EACCES;
        return -1;
    }
    if (audit) {
        say_refused(program, " names its own audit library (linked with --audit); it cannot run here\n");
        errno = EACCES;
        return -1;
    }
    return 0;
}

/* The PATH glibc's execvp family and posix_spawnp search: the caller's own, not the one in envp
 * (see execvpe(3)). The wrappers walk it themselves and start each full path they checked, so the
 * file that was checked is the file that starts. Each call writes the next candidate into out and
 * returns 1, or returns 0 at the end. An entry too long for out is skipped. */
static int next_in_path(const char **cursor, const char *file, char *out, size_t out_size) {
    while (*cursor) {
        const char *path = *cursor;
        const char *colon = strchr(path, ':');
        size_t len = colon ? (size_t)(colon - path) : strlen(path);
        *cursor = colon ? colon + 1 : NULL;
        if (len + 2 + strlen(file) >= out_size) continue;
        if (len == 0) {
            strcpy(out, file);
        } else {
            memcpy(out, path, len);
            out[len] = '/';
            strcpy(out + len + 1, file);
        }
        return 1;
    }
    return 0;
}

/* The errors after which glibc tries the next PATH entry (EACCES is also remembered). */
static int try_next_in_path(int err) {
    return err == EACCES || err == ENOENT || err == ENOTDIR || err == ESTALE || err == ENODEV ||
           err == ETIMEDOUT;
}

typedef int (*orig_execve_fn)(const char *, char *const[], char *const[]);
int execve(const char *pathname, char *const argv[], char *const envp[]) {
    if (!exec_env_ready() || is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    if (check_program_at(AT_FDCWD, pathname, 0, 0, argv) != 0) return -1;
    SANDBOX_ENV(env, envp, -1);
    orig_execve_fn orig = dlsym(RTLD_NEXT, "execve");
    return orig(pathname, argv, env);
}

typedef int (*orig_execveat_fn)(int, const char *, char *const[], char *const[], int);
int execveat(int dirfd, const char *pathname, char *const argv[], char *const envp[], int flags) {
    if (!exec_env_ready() || !pathname) BLOCK_AND_RETURN(-1);
    if (!(pathname[0] == '\0' && (flags & AT_EMPTY_PATH)) && is_path_blocked_at(dirfd, pathname))
        BLOCK_AND_RETURN(-1);
    if (check_program_at(dirfd, pathname, flags, 0, argv) != 0) return -1;
    SANDBOX_ENV(env, envp, -1);
    orig_execveat_fn orig = dlsym(RTLD_NEXT, "execveat");
    return orig(dirfd, pathname, argv, env, flags);
}

typedef int (*orig_fexecve_fn)(int, char *const[], char *const[]);
int fexecve(int fd, char *const argv[], char *const envp[]) {
    if (!exec_env_ready()) BLOCK_AND_RETURN(-1);
    if (check_program_fd(fd, "program", 0, argv) != 0) return -1;
    SANDBOX_ENV(env, envp, -1);
    orig_fexecve_fn orig = dlsym(RTLD_NEXT, "fexecve");
    return orig(fd, argv, env);
}

int execv(const char *pathname, char *const argv[]) {
    return execve(pathname, argv, environ);
}

/* Start a file that the kernel answered ENOEXEC for (a script with no "#!") with /bin/sh, the way
 * glibc's execvp does. */
static int exec_with_shell(const char *path, char *const argv[], char *const envp[]) {
    size_t argc = 0;
    while (argv && argv[argc]) argc++;
    char **shargv = alloca((argc + 3) * sizeof(char *));
    shargv[0] = (char *)"/bin/sh";
    shargv[1] = (char *)path;
    for (size_t i = 1; i < argc; i++) shargv[i + 1] = argv[i];
    shargv[argc < 1 ? 2 : argc + 1] = NULL;
    return execve("/bin/sh", shargv, envp);
}

int execvpe(const char *file, char *const argv[], char *const envp[]) {
    if (!exec_env_ready() || !file) BLOCK_AND_RETURN(-1);
    if (!file[0]) {
        errno = ENOENT;
        return -1;
    }
    if (strchr(file, '/')) {
        execve(file, argv, envp);
        if (errno == ENOEXEC) exec_with_shell(file, argv, envp);
        return -1;
    }
    /* Try each PATH entry like glibc: remember EACCES, skip missing files, stop on other errors. */
    const char *cursor = getenv("PATH");
    if (!cursor) cursor = "/bin:/usr/bin";
    int saw_eacces = 0;
    char full[PATH_MAX];
    while (next_in_path(&cursor, file, full, sizeof(full))) {
        execve(full, argv, envp);
        if (errno == ENOEXEC) {
            exec_with_shell(full, argv, envp);
            return -1;
        }
        if (!try_next_in_path(errno)) return -1;
        if (errno == EACCES) saw_eacces = 1;
    }
    errno = saw_eacces ? EACCES : ENOENT;
    return -1;
}

int execvp(const char *file, char *const argv[]) {
    return execvpe(file, argv, environ);
}

/* execl, execlp, execle: gather the variadic arguments, then use the wrappers above. */
#define COLLECT_ARGS(argv, arg0, ap) \
    size_t argv##_n = 1; \
    va_start(ap, arg0); \
    while (va_arg(ap, char *)) argv##_n++; \
    va_end(ap); \
    char **argv = alloca((argv##_n + 1) * sizeof(char *)); \
    argv[0] = (char *)arg0; \
    va_start(ap, arg0); \
    for (size_t i_ = 1; i_ <= argv##_n; i_++) argv[i_] = va_arg(ap, char *);

int execl(const char *pathname, const char *arg, ...) {
    va_list ap;
    COLLECT_ARGS(argv, arg, ap)
    va_end(ap);
    return execve(pathname, argv, environ);
}

int execlp(const char *file, const char *arg, ...) {
    va_list ap;
    COLLECT_ARGS(argv, arg, ap)
    va_end(ap);
    return execvpe(file, argv, environ);
}

int execle(const char *pathname, const char *arg, ...) {
    va_list ap;
    COLLECT_ARGS(argv, arg, ap)
    char *const *envp = va_arg(ap, char *const *);
    va_end(ap);
    return execve(pathname, argv, envp);
}

typedef int (*orig_posix_spawn_fn)(pid_t *, const char *, const posix_spawn_file_actions_t *,
                                   const posix_spawnattr_t *, char *const[], char *const[]);
int posix_spawn(pid_t *pid, const char *path, const posix_spawn_file_actions_t *file_actions,
                const posix_spawnattr_t *attrp, char *const argv[], char *const envp[]) {
    if (!exec_env_ready() || is_path_blocked(path)) return EACCES;
    if (check_program_at(AT_FDCWD, path, 0, 0, argv) != 0) return errno;
    SANDBOX_ENV(env, envp, ENOMEM);
    orig_posix_spawn_fn orig = dlsym(RTLD_NEXT, "posix_spawn");
    return orig(pid, path, file_actions, attrp, argv, env);
}

int posix_spawnp(pid_t *pid, const char *file, const posix_spawn_file_actions_t *file_actions,
                 const posix_spawnattr_t *attrp, char *const argv[], char *const envp[]) {
    if (!exec_env_ready() || !file) return EACCES;
    if (!file[0]) return ENOENT;
    if (strchr(file, '/')) return posix_spawn(pid, file, file_actions, attrp, argv, envp);
    /* posix_spawn on each full path, like the execvpe loop: a refused or missing entry moves on to
     * the next, and the file checked is the file that starts. */
    const char *cursor = getenv("PATH");
    if (!cursor) cursor = "/bin:/usr/bin";
    int saw_eacces = 0;
    char full[PATH_MAX];
    while (next_in_path(&cursor, file, full, sizeof(full))) {
        int err = posix_spawn(pid, full, file_actions, attrp, argv, envp);
        if (err == 0 || !try_next_in_path(err)) return err;
        if (err == EACCES) saw_eacces = 1;
    }
    return saw_eacces ? EACCES : ENOENT;
}

/*
 * system() and popen() start "/bin/sh -c command". glibc's own versions read the shared `environ`,
 * which another thread can change at any moment, so they are replaced: the shell is started with
 * posix_spawn above, which builds the sandboxed environment on this call's stack.
 */
static int spawn_shell(pid_t *pid, const char *command, const posix_spawn_file_actions_t *fa,
                       const posix_spawnattr_t *attr) {
    char *argv[] = {(char *)"sh", (char *)"-c", (char *)command, NULL};
    return posix_spawn(pid, "/bin/sh", fa, attr, argv, environ);
}

int system(const char *command) {
    if (!exec_env_ready()) BLOCK_AND_RETURN(-1);
    if (!command) return 1;  /* a shell is available */

    /* As POSIX asks: ignore SIGINT and SIGQUIT and block SIGCHLD while the shell runs; the shell
     * gets the default handlers and the caller's mask. */
    struct sigaction ignore, old_int, old_quit;
    sigset_t block, old_mask;
    memset(&ignore, 0, sizeof(ignore));
    ignore.sa_handler = SIG_IGN;
    sigemptyset(&ignore.sa_mask);
    sigaction(SIGINT, &ignore, &old_int);
    sigaction(SIGQUIT, &ignore, &old_quit);
    sigemptyset(&block);
    sigaddset(&block, SIGCHLD);
    sigprocmask(SIG_BLOCK, &block, &old_mask);

    posix_spawnattr_t attr;
    posix_spawnattr_init(&attr);
    sigset_t defaults;
    sigemptyset(&defaults);
    if (old_int.sa_handler != SIG_IGN) sigaddset(&defaults, SIGINT);
    if (old_quit.sa_handler != SIG_IGN) sigaddset(&defaults, SIGQUIT);
    posix_spawnattr_setsigdefault(&attr, &defaults);
    posix_spawnattr_setsigmask(&attr, &old_mask);
    posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK);

    pid_t pid;
    int status = -1;
    int err = spawn_shell(&pid, command, NULL, &attr);
    posix_spawnattr_destroy(&attr);
    if (err == 0) {
        while (waitpid(pid, &status, 0) < 0) {
            if (errno != EINTR) {
                status = -1;
                break;
            }
        }
    } else {
        status = W_EXITCODE(127, 0);  /* the shell could not start, as glibc reports it */
    }

    sigaction(SIGINT, &old_int, NULL);
    sigaction(SIGQUIT, &old_quit, NULL);
    sigprocmask(SIG_SETMASK, &old_mask, NULL);
    return status;
}

/* popen'd streams and their shells, so pclose can wait for the right one. */
#define MAX_POPEN 256
static struct { FILE *stream; pid_t pid; } popen_table[MAX_POPEN];
static pthread_mutex_t popen_lock = PTHREAD_MUTEX_INITIALIZER;

FILE *popen(const char *command, const char *type) {
    if (!exec_env_ready()) BLOCK_AND_RETURN(NULL);
    if (!command || !type || (type[0] != 'r' && type[0] != 'w')) {
        errno = EINVAL;
        return NULL;
    }
    int reading = type[0] == 'r';
    int cloexec = strchr(type, 'e') != NULL;
    int fds[2];
    if (pipe2(fds, O_CLOEXEC) != 0) return NULL;
    int parent_end = reading ? fds[0] : fds[1];
    int child_end = reading ? fds[1] : fds[0];
    int child_target = reading ? STDOUT_FILENO : STDIN_FILENO;

    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    /* dup2 onto the target clears close-on-exec, also when the two are the same fd (glibc 2.29+). */
    posix_spawn_file_actions_adddup2(&fa, child_end, child_target);
    pthread_mutex_lock(&popen_lock);
    /* POSIX: the new shell does not keep the other popen streams open. */
    for (int i = 0; i < MAX_POPEN; i++) {
        if (popen_table[i].stream) {
            int other = fileno(popen_table[i].stream);
            if (other != child_target) posix_spawn_file_actions_addclose(&fa, other);
        }
    }
    pid_t pid;
    int err = spawn_shell(&pid, command, &fa, NULL);
    posix_spawn_file_actions_destroy(&fa);
    close(child_end);
    if (err != 0) {
        pthread_mutex_unlock(&popen_lock);
        close(parent_end);
        errno = err;
        return NULL;
    }
    if (!cloexec) fcntl(parent_end, F_SETFD, 0);
    FILE *stream = fdopen(parent_end, reading ? "r" : "w");
    if (!stream) {
        int e = errno;
        pthread_mutex_unlock(&popen_lock);
        close(parent_end);
        waitpid(pid, NULL, 0);
        errno = e;
        return NULL;
    }
    int slot = -1;
    for (int i = 0; i < MAX_POPEN && slot < 0; i++) {
        if (!popen_table[i].stream) slot = i;
    }
    if (slot < 0) {
        pthread_mutex_unlock(&popen_lock);
        fclose(stream);
        waitpid(pid, NULL, 0);
        errno = EMFILE;
        return NULL;
    }
    popen_table[slot].stream = stream;
    popen_table[slot].pid = pid;
    pthread_mutex_unlock(&popen_lock);
    return stream;
}

typedef int (*orig_pclose_fn)(FILE *);
int pclose(FILE *stream) {
    pid_t pid = -1;
    pthread_mutex_lock(&popen_lock);
    for (int i = 0; i < MAX_POPEN; i++) {
        if (stream && popen_table[i].stream == stream) {
            pid = popen_table[i].pid;
            popen_table[i].stream = NULL;
            break;
        }
    }
    pthread_mutex_unlock(&popen_lock);
    if (pid < 0) {
        orig_pclose_fn orig = dlsym(RTLD_NEXT, "pclose");
        return orig(stream);
    }
    fclose(stream);
    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return -1;
    }
    return status;
}

/* mmap takes an fd, which had to be opened first, which is already checked, so it is not intercepted. */

typedef int (*orig_nftw_fn)(const char *, int (*)(const char *, const struct stat *, int, struct FTW *), int, int);
int nftw(const char *dirpath, int (*fn)(const char *, const struct stat *, int, struct FTW *), int nopenfd, int flags) {
    if (is_path_blocked(dirpath)) BLOCK_AND_RETURN(-1);
    orig_nftw_fn orig = dlsym(RTLD_NEXT, "nftw");
    return orig(dirpath, fn, nopenfd, flags);
}

typedef int (*orig_ftw_fn)(const char *, int (*)(const char *, const struct stat *, int), int);
int ftw(const char *dirpath, int (*fn)(const char *, const struct stat *, int), int nopenfd) {
    if (is_path_blocked(dirpath)) BLOCK_AND_RETURN(-1);
    orig_ftw_fn orig = dlsym(RTLD_NEXT, "ftw");
    return orig(dirpath, fn, nopenfd);
}

typedef int (*orig_utime_fn)(const char *, const struct utimbuf *);
int utime(const char *filename, const struct utimbuf *times) {
    if (is_path_blocked(filename)) BLOCK_AND_RETURN(-1);
    orig_utime_fn orig = dlsym(RTLD_NEXT, "utime");
    return orig(filename, times);
}

typedef int (*orig_utimes_fn)(const char *, const struct timeval[2]);
int utimes(const char *filename, const struct timeval times[2]) {
    if (is_path_blocked(filename)) BLOCK_AND_RETURN(-1);
    orig_utimes_fn orig = dlsym(RTLD_NEXT, "utimes");
    return orig(filename, times);
}

typedef int (*orig_utimensat_fn)(int, const char *, const struct timespec[2], int);
int utimensat(int dirfd, const char *pathname, const struct timespec times[2], int flags) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_utimensat_fn orig = dlsym(RTLD_NEXT, "utimensat");
    return orig(dirfd, pathname, times, flags);
}

typedef int (*orig_futimesat_fn)(int, const char *, const struct timeval[2]);
int futimesat(int dirfd, const char *pathname, const struct timeval times[2]) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_futimesat_fn orig = dlsym(RTLD_NEXT, "futimesat");
    return orig(dirfd, pathname, times);
}

typedef int (*orig_mknod_fn)(const char *, mode_t, dev_t);
int mknod(const char *pathname, mode_t mode, dev_t dev) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_mknod_fn orig = dlsym(RTLD_NEXT, "mknod");
    return orig(pathname, mode, dev);
}

typedef int (*orig_mknodat_fn)(int, const char *, mode_t, dev_t);
int mknodat(int dirfd, const char *pathname, mode_t mode, dev_t dev) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_mknodat_fn orig = dlsym(RTLD_NEXT, "mknodat");
    return orig(dirfd, pathname, mode, dev);
}

typedef int (*orig_mkfifo_fn)(const char *, mode_t);
int mkfifo(const char *pathname, mode_t mode) {
    if (is_path_blocked(pathname)) BLOCK_AND_RETURN(-1);
    orig_mkfifo_fn orig = dlsym(RTLD_NEXT, "mkfifo");
    return orig(pathname, mode);
}

typedef int (*orig_mkfifoat_fn)(int, const char *, mode_t);
int mkfifoat(int dirfd, const char *pathname, mode_t mode) {
    if (is_path_blocked_at(dirfd, pathname)) BLOCK_AND_RETURN(-1);
    orig_mkfifoat_fn orig = dlsym(RTLD_NEXT, "mkfifoat");
    return orig(dirfd, pathname, mode);
}

/* Raw syscall() interception: catches bypasses such as ctypes.CDLL(None).syscall(SYS_open, b"/app/server.py", 0).
 * On x86_64 the variadic and fixed-argument ABIs use the same registers, and the kernel ignores extra ones. */

typedef long (*orig_syscall_fn)(long, long, long, long, long, long, long);

long syscall(long number, ...) {
    ensure_initialized();

    va_list ap;
    va_start(ap, number);
    long arg1 = va_arg(ap, long);
    long arg2 = va_arg(ap, long);
    long arg3 = va_arg(ap, long);
    long arg4 = va_arg(ap, long);
    long arg5 = va_arg(ap, long);
    long arg6 = va_arg(ap, long);
    va_end(ap);

    orig_syscall_fn real = (orig_syscall_fn)dlsym(RTLD_NEXT, "syscall");

    /* A raw execve/execveat goes through the execve wrappers, so it too gets the sandbox back. */
#ifdef SYS_execve
    if (number == SYS_execve) {
        return execve((const char *)arg1, (char *const *)arg2, (char *const *)arg3);
    }
#endif
#ifdef SYS_execveat
    if (number == SYS_execveat) {
        return execveat((int)arg1, (const char *)arg2, (char *const *)arg3, (char *const *)arg4, (int)arg5);
    }
#endif

    switch (number) {

    /* Group A: path in arg1 (open, stat, access, unlink, mkdir, chmod, chdir, ...). */
#ifdef SYS_open
    case SYS_open:
#endif
#ifdef SYS_stat
    case SYS_stat:
#endif
#ifdef SYS_lstat
    case SYS_lstat:
#endif
#ifdef SYS_access
    case SYS_access:
#endif
#ifdef SYS_creat
    case SYS_creat:
#endif
#ifdef SYS_unlink
    case SYS_unlink:
#endif
#ifdef SYS_rmdir
    case SYS_rmdir:
#endif
#ifdef SYS_mkdir
    case SYS_mkdir:
#endif
#ifdef SYS_readlink
    case SYS_readlink:
#endif
#ifdef SYS_chmod
    case SYS_chmod:
#endif
#ifdef SYS_chown
    case SYS_chown:
#endif
#ifdef SYS_lchown
    case SYS_lchown:
#endif
#ifdef SYS_chdir
    case SYS_chdir:
#endif
#ifdef SYS_truncate
    case SYS_truncate:
#endif
#ifdef SYS_execve
    case SYS_execve:
#endif
    {
        const char *path = (const char *)arg1;
        if (path && is_path_blocked(path)) {
            DEBUG_LOG("syscall(%ld) blocked path: %s", number, path);
            errno = EACCES;
            return -1;
        }
        break;
    }

    /* Group B: dirfd in arg1, path in arg2 (the *at variants, execveat, statx). */
#ifdef SYS_openat
    case SYS_openat:
#endif
#ifdef SYS_newfstatat
    case SYS_newfstatat:
#endif
#ifdef SYS_unlinkat
    case SYS_unlinkat:
#endif
#ifdef SYS_mkdirat
    case SYS_mkdirat:
#endif
#ifdef SYS_fchmodat
    case SYS_fchmodat:
#endif
#ifdef SYS_fchownat
    case SYS_fchownat:
#endif
#ifdef SYS_faccessat
    case SYS_faccessat:
#endif
#ifdef SYS_readlinkat
    case SYS_readlinkat:
#endif
#ifdef SYS_execveat
    case SYS_execveat:
#endif
#ifdef SYS_statx
    case SYS_statx:
#endif
#ifdef SYS_openat2
    case SYS_openat2:
#endif
#ifdef SYS_faccessat2
    case SYS_faccessat2:
#endif
    {
        int dirfd = (int)arg1;
        const char *path = (const char *)arg2;
        if (path && is_path_blocked_at(dirfd, path)) {
            DEBUG_LOG("syscall(%ld) blocked at-path: %s", number, path);
            errno = EACCES;
            return -1;
        }
        break;
    }

    /* Group C: two paths in arg1 and arg2 (rename, link). */
#ifdef SYS_rename
    case SYS_rename:
#endif
#ifdef SYS_link
    case SYS_link:
#endif
    {
        const char *p1 = (const char *)arg1;
        const char *p2 = (const char *)arg2;
        if ((p1 && is_path_blocked(p1)) || (p2 && is_path_blocked(p2))) {
            DEBUG_LOG("syscall(%ld) blocked dual-path", number);
            errno = EACCES;
            return -1;
        }
        break;
    }

    /* Group D: two dirfd and path pairs (renameat, renameat2, linkat). */
#ifdef SYS_renameat
    case SYS_renameat:
#endif
#ifdef SYS_renameat2
    case SYS_renameat2:
#endif
#ifdef SYS_linkat
    case SYS_linkat:
#endif
    {
        int dirfd1 = (int)arg1;
        const char *p1 = (const char *)arg2;
        int dirfd2 = (int)arg3;
        const char *p2 = (const char *)arg4;
        if ((p1 && is_path_blocked_at(dirfd1, p1)) ||
            (p2 && is_path_blocked_at(dirfd2, p2))) {
            DEBUG_LOG("syscall(%ld) blocked dual-at-path", number);
            errno = EACCES;
            return -1;
        }
        break;
    }

    /* Group E: symlink(target, linkpath) in arg1 and arg2. */
#ifdef SYS_symlink
    case SYS_symlink:
    {
        const char *target = (const char *)arg1;
        const char *linkpath = (const char *)arg2;
        if ((linkpath && is_path_blocked(linkpath)) ||
            (target && is_path_blocked(target))) {
            DEBUG_LOG("syscall(symlink) blocked");
            errno = EACCES;
            return -1;
        }
        break;
    }
#endif

    /* Group F: symlinkat(target, newdirfd, linkpath) in arg1 to arg3. */
#ifdef SYS_symlinkat
    case SYS_symlinkat:
    {
        const char *target = (const char *)arg1;
        int newdirfd = (int)arg2;
        const char *linkpath = (const char *)arg3;
        if ((linkpath && is_path_blocked_at(newdirfd, linkpath)) ||
            (target && is_path_blocked(target))) {
            DEBUG_LOG("syscall(symlinkat) blocked");
            errno = EACCES;
            return -1;
        }
        break;
    }
#endif

    default:
        break;
    }

    return real(number, arg1, arg2, arg3, arg4, arg5, arg6);
}

__attribute__((constructor))
static void sandbox_init(void) {
    ensure_initialized();
    DEBUG_LOG("Sandbox filesystem interception active");
}

__attribute__((destructor))
static void sandbox_cleanup(void) {
    DEBUG_LOG("Sandbox cleanup");
    for (int i = 0; i < blocked_paths_count; i++) {
        free(blocked_paths[i]);
    }
}


/*
 * The world's clock. A call sees the time of the world it runs in, as the other apps do: the code
 * app passes SANDBOX_CLOCK_OFFSET, the seconds from the real clock to the world's, and every read of
 * the wall clock is shifted by it. Clocks that measure elapsed time (CLOCK_MONOTONIC and the rest) are
 * left alone, so timeouts and durations are unchanged.
 */
static double world_clock_offset = 0.0;
static pthread_once_t world_clock_once = PTHREAD_ONCE_INIT;

static void init_world_clock(void) {
    const char *value = getenv("SANDBOX_CLOCK_OFFSET");
    if (value && *value) {
        char *end = NULL;
        double parsed = strtod(value, &end);
        if (end && *end == '\0') world_clock_offset = parsed;
    }
}

static void shift_timespec(struct timespec *ts) {
    pthread_once(&world_clock_once, init_world_clock);
    if (world_clock_offset == 0.0) return;
    long long whole = (long long)world_clock_offset;
    long long nanos = ts->tv_nsec + (long long)((world_clock_offset - (double)whole) * 1e9);
    long long seconds = (long long)ts->tv_sec + whole;
    while (nanos < 0) { nanos += 1000000000LL; seconds -= 1; }
    while (nanos >= 1000000000LL) { nanos -= 1000000000LL; seconds += 1; }
    ts->tv_sec = (time_t)seconds;
    ts->tv_nsec = (long)nanos;
}

typedef int (*orig_clock_gettime_fn)(clockid_t, struct timespec *);
int clock_gettime(clockid_t clock_id, struct timespec *tp) {
    orig_clock_gettime_fn orig = dlsym(RTLD_NEXT, "clock_gettime");
    int rc = orig(clock_id, tp);
    if (rc == 0 && (clock_id == CLOCK_REALTIME || clock_id == CLOCK_REALTIME_COARSE)) shift_timespec(tp);
    return rc;
}

typedef int (*orig_gettimeofday_fn)(struct timeval *restrict, void *restrict);
int gettimeofday(struct timeval *restrict tv, void *restrict tz) {
    orig_gettimeofday_fn orig = dlsym(RTLD_NEXT, "gettimeofday");
    int rc = orig(tv, tz);
    if (rc == 0 && tv) {
        struct timespec ts = {tv->tv_sec, (long)tv->tv_usec * 1000};
        shift_timespec(&ts);
        tv->tv_sec = ts.tv_sec;
        tv->tv_usec = ts.tv_nsec / 1000;
    }
    return rc;
}

typedef time_t (*orig_time_fn)(time_t *);
time_t time(time_t *tloc) {
    orig_time_fn orig = dlsym(RTLD_NEXT, "time");
    struct timespec ts = {orig(NULL), 0};
    shift_timespec(&ts);
    if (tloc) *tloc = ts.tv_sec;
    return ts.tv_sec;
}
