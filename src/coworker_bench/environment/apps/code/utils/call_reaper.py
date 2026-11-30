"""Run one code call's shell, then stop every program it started.

Usage: python -I call_reaper.py <sandbox_library> <command>

The server starts this script for each call, outside the sandbox (it needs /proc). It marks itself a
child subreaper, so a program whose parent dies, even one that left the process group (`setsid`,
`nohup ... &`, a double fork), is handed to this script instead of init.

Where the world runs as root, the reaper starts the shell as a dedicated unprivileged user with no extra
groups or capabilities. That user cannot open /proc/<pid>/mem of any other user's process, so none of the
world's processes can be taken over to get the network back. See call_identity.

When the shell exits, or the server sends SIGTERM on timeout, the script kills every program still in the
tree, then exits. Where the call runs as the same user, its code can kill the script; the server is a
subreaper too, so the orphans go to it and _sweep in sandbox.py kills them. Where the call runs as another
user it cannot signal the script at all.

Before the shell starts, the script installs a seccomp filter (after PR_SET_NO_NEW_PRIVS, so it needs no
privilege). Every program the shell starts inherits it, static programs and raw system calls included.
socket() fails with EACCES for every family but AF_UNIX and AF_NETLINK, so the code cannot reach the world's
port, the apps' loopback ports or anything else; the only way out is the gateway behind the agent's tool
calls. The filter also refuses the calls that could borrow a socket the server holds, make one another way, or
make a namespace or mount (io_uring, pidfd_getfd, ptrace, process_vm_*, unshare, setns, clone with a
CLONE_NEW* flag, mount and its relatives). If the filter cannot be installed, the command is not run.

The script exits the way the shell did: with its exit code, or the signal that killed it.
"""

import ctypes
import os
import platform
import signal
import struct
import subprocess
import sys

# Runs standalone under `python -I`, so it imports only the standard library.

PR_SET_CHILD_SUBREAPER = 36
PR_SET_NO_NEW_PRIVS = 38
PR_SET_DUMPABLE = 4
PR_SET_SECCOMP = 22
SECCOMP_MODE_FILTER = 2

BPF_LD_W_ABS = 0x20
BPF_JEQ_K = 0x15
BPF_JSET_K = 0x45
BPF_RET_K = 0x06
SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_ERRNO = 0x00050000
EACCES = 13
ENOSYS = 38
# struct seccomp_data: nr at 0, arch at 4, args[0] at 16 (its low word, little-endian)
OFF_NR, OFF_ARCH, OFF_ARG0 = 0, 4, 16
AF_UNIX, AF_NETLINK = 1, 16
X32_SYSCALL_BIT = 0x40000000

# Same number on both architectures. clone3 keeps its flags in a struct the filter cannot read, so it
# answers ENOSYS and libc falls back to clone.
_MOUNT_API = (
    428,
    429,
    430,
    431,
    432,
    433,
    442,
)  # open_tree, move_mount, fsopen, fsconfig, fsmount, fspick, mount_setattr
CLONE3 = 435
# clone() flags that make a namespace: NEWNS, NEWCGROUP, NEWUTS, NEWIPC, NEWUSER, NEWPID, NEWNET
CLONE_NEW_MASK = 0x7E020000

# arch -> (AUDIT_ARCH, socket, clone, syscalls refused whatever their arguments)
_ARCHES = {
    "x86_64": (
        0xC000003E,
        41,
        56,
        (
            101,  # ptrace
            310,
            311,  # process_vm_readv, process_vm_writev
            425,
            426,
            427,  # io_uring_setup, _enter, _register
            438,  # pidfd_getfd
            165,
            166,
            155,
            161,  # mount, umount2, pivot_root, chroot
            272,
            308,  # unshare, setns
            *_MOUNT_API,
        ),
    ),
    "aarch64": (
        0xC00000B7,
        198,
        220,
        (
            117,  # ptrace
            270,
            271,  # process_vm_readv, process_vm_writev
            425,
            426,
            427,
            438,
            40,
            39,
            41,
            51,  # mount, umount2, pivot_root, chroot
            97,
            268,  # unshare, setns
            *_MOUNT_API,
        ),
    ),
}


def network_filter(machine: str) -> bytes:
    """The BPF program, as `struct sock_filter`s, that blocks internet sockets.

    Allowed: every system call except the listed ones, socket() only for AF_UNIX and AF_NETLINK (an
    allow-list, so a family added to the kernel later stays refused), and clone() without a namespace flag.
    The listed calls could undo the filter: borrow a socket the server holds, make one another way, or make
    a namespace or mount. A call through another ABI (32-bit, x32) is refused outright, since it could reach
    them by a number unknown here. Raises OSError for an architecture with no table.
    """
    if machine not in _ARCHES:
        raise OSError(38, f"no network filter for the {machine} architecture")
    audit_arch, socket_nr, clone_nr, refused = _ARCHES[machine]
    program: list[tuple[int, int, int, int]] = []
    labels: dict[str, int] = {}
    jumps: dict[int, tuple[str, str]] = {}

    def op(code, k, jt="", jf=""):
        jumps[len(program)] = (jt, jf)
        program.append((code, 0, 0, k))

    def label(name):
        labels[name] = len(program)

    # Jumps only go forward, so each branch that ends in "allow" has its own RET.
    op(BPF_LD_W_ABS, OFF_ARCH)
    op(BPF_JEQ_K, audit_arch, jt="native", jf="deny")
    label("native")
    op(BPF_LD_W_ABS, OFF_NR)
    if machine == "x86_64":
        op(BPF_JSET_K, X32_SYSCALL_BIT, jt="deny", jf="is_socket")
    label("is_socket")
    op(BPF_JEQ_K, socket_nr, jt="socket", jf="is_clone")
    label("is_clone")
    op(BPF_JEQ_K, clone_nr, jt="clone", jf="is_clone3")
    label("is_clone3")
    op(BPF_JEQ_K, CLONE3, jt="enosys", jf="n1")
    for i, nr in enumerate(refused):
        label(f"n{i + 1}")
        nxt = f"n{i + 2}" if i + 1 < len(refused) else "allow"
        op(BPF_JEQ_K, nr, jt="deny", jf=nxt)
    label("allow")
    op(BPF_RET_K, SECCOMP_RET_ALLOW)
    label("socket")
    op(BPF_LD_W_ABS, OFF_ARG0)
    op(BPF_JEQ_K, AF_UNIX, jt="allow2", jf="nl")
    label("nl")
    op(BPF_JEQ_K, AF_NETLINK, jt="allow2", jf="deny")
    label("allow2")
    op(BPF_RET_K, SECCOMP_RET_ALLOW)
    label("clone")
    op(BPF_LD_W_ABS, OFF_ARG0)
    op(BPF_JSET_K, CLONE_NEW_MASK, jt="deny", jf="allow3")
    label("allow3")
    op(BPF_RET_K, SECCOMP_RET_ALLOW)
    label("enosys")
    op(BPF_RET_K, SECCOMP_RET_ERRNO | ENOSYS)
    label("deny")
    op(BPF_RET_K, SECCOMP_RET_ERRNO | EACCES)

    out = bytearray()
    for i, (code, _, _, k) in enumerate(program):
        jt, jf = jumps[i]
        jt_off = labels[jt] - i - 1 if jt else 0
        jf_off = labels[jf] - i - 1 if jf else 0
        assert 0 <= jt_off < 256 and 0 <= jf_off < 256
        out += struct.pack("=HBBI", code, jt_off, jf_off, k)
    return bytes(out)


def block_internet_sockets() -> None:
    """Install the filter on this process; programs it starts inherit it.

    Raises OSError when the kernel or container refuses, or the architecture has no filter."""
    program = network_filter(platform.machine())
    libc = ctypes.CDLL(None, use_errno=True)

    class SockFprog(ctypes.Structure):
        _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(program, len(program))
    fprog = SockFprog(len(program) // 8, ctypes.cast(buffer, ctypes.c_void_p))
    if (
        libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0
        or libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0
    ):
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))


class _StopRequested(Exception):
    pass


# The user a call runs as when the world runs as root. It has an /etc/passwd entry so `whoami` and git work.
DEFAULT_CALL_UID = 10001


def call_identity() -> tuple[int, int] | None:
    """The (uid, gid) a call runs as, or None when this process is not root and cannot change user.

    Then the call runs as the same user, protected only by make_undumpable and the filter.
    CODE_SANDBOX_UID and CODE_SANDBOX_GID override the default; the group defaults to the uid.

    Raises ValueError if the configured user is root."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    uid = int(os.environ.get("CODE_SANDBOX_UID", DEFAULT_CALL_UID))
    gid = int(os.environ.get("CODE_SANDBOX_GID", uid))
    if uid == 0 or gid == 0:
        raise ValueError("CODE_SANDBOX_UID and CODE_SANDBOX_GID must not be root")
    return uid, gid


def make_undumpable() -> None:
    """Make this process non-dumpable, so the call's code cannot read or write its memory.

    The call's parents (this reaper, the server) have no filter, so a same-user call could write code into
    them through `/proc/<ppid>/mem` and get the network. A non-dumpable process's /proc files belong to root,
    so the open fails with EACCES. Linux resets the flag on exec, so each process sets it itself.

    Raises OSError if the kernel refuses."""
    if not sys.platform.startswith("linux"):
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))


def _stop_requested(signum, frame):
    raise _StopRequested


def children_by_parent() -> dict[int, list[int]]:
    """Every live process, grouped by parent pid.

    Scans /proc/*/stat because /proc/self/task/*/children is not on every kernel. The server imports this too.
    """
    tree: dict[int, list[int]] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as f:
                stat = f.read()
        except OSError:
            continue
        # Read as bytes: the command name, set by the process, may not be text. It may hold spaces or ")", so
        # the parent pid is the 2nd field after the LAST ")". A malformed line is skipped.
        try:
            parent = int(stat[stat.rindex(b")") + 2 :].split()[1])
        except (ValueError, IndexError):
            continue
        tree.setdefault(parent, []).append(int(entry))
    return tree


def _kill_tree() -> None:
    """Kill every descendant, repeating because a killed child hands its children to us."""
    while True:
        children = children_by_parent().get(os.getpid(), [])
        for pid in children:
            os.kill(pid, signal.SIGKILL)
        for pid in children:
            try:
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass
        if not children:
            try:
                os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return


def main() -> None:
    library, command = sys.argv[1], sys.argv[2]
    try:
        block_internet_sockets()
    except OSError as e:
        sys.exit(f"cannot give the call an isolated network, so it was not run: {e}")
    try:
        make_undumpable()
    except OSError as e:
        sys.exit(f"cannot protect this process's memory from the call, so it was not run: {e}")
    if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        sys.exit(f"could not track the call's programs: {os.strerror(ctypes.get_errno())}")

    try:
        identity = call_identity()
    except ValueError as e:
        sys.exit(f"cannot choose a user for the call, so it was not run: {e}")

    status = None
    signal.signal(signal.SIGTERM, _stop_requested)
    try:
        # restore_signals gives the shell the default SIGPIPE and SIGXFSZ, which Python ignores. user, group and
        # extra_groups apply before exec, after the filter is on.
        try:
            shell = subprocess.Popen(
                ["bash", "-c", command],
                env={**os.environ, "LD_PRELOAD": library},
                restore_signals=True,
                **({"user": identity[0], "group": identity[1], "extra_groups": []} if identity else {}),
            )
        except OSError as e:
            sys.exit(f"cannot start the call as its own user, so it was not run: {e}")
        status = os.waitpid(shell.pid, 0)[1]
    except _StopRequested:
        pass
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        _kill_tree()

    if status is None:
        sys.exit(1)
    if os.WIFSIGNALED(status):
        # Die of the same signal so the server sees the shell's return code.
        sig = os.WTERMSIG(status)
        if sig not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(sig, signal.SIG_DFL)
        os.kill(os.getpid(), sig)
    sys.exit(os.waitstatus_to_exitcode(status))


if __name__ == "__main__":
    main()
