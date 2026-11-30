"""The code sandbox: every program a call starts stops when the call ends, and the timeout bounds the call."""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("app_kit")
CODE = Path(__file__).resolve().parents[2] / "src" / "coworker_bench" / "environment" / "apps" / "code"
sys.path.insert(0, str(CODE))
# The code app reads its settings once, at import, so every test shares one folder and resets it.
ROOT = Path(tempfile.mkdtemp(prefix="code-test-"))
ROOT.chmod(0o755)  # as root, a call runs as another user, which must be able to reach its folder
TIMEOUT = 2
os.environ["APP_FS_ROOT"] = str(ROOT / "fs")
os.environ["STATE_LOCATION"] = str(ROOT / "state")
os.environ["CODE_EXEC_COMMAND_TIMEOUT"] = str(TIMEOUT)
os.environ.pop("CODE_EXEC_ALLOWED_ACTORS", None)


def _sandbox_library() -> str | None:
    if shutil.which("gcc") is None:
        return "/app/lib/sandbox_fs.so" if os.path.exists("/app/lib/sandbox_fs.so") else None
    built = ROOT / "sandbox_fs.so"
    subprocess.run(
        ["gcc", "-shared", "-fPIC", "-O2", "-o", str(built), str(CODE / "sandbox_fs.c"), "-ldl", "-lpthread"],
        check=True,
    )
    return str(built)


LIBRARY = _sandbox_library()
if LIBRARY is None:
    pytest.skip("no sandbox library and no gcc to build it", allow_module_level=True)
os.environ["SANDBOX_LIBRARY_PATH"] = LIBRARY


@pytest.fixture
def fs() -> Path:
    shutil.rmtree(ROOT / "fs", ignore_errors=True)
    (ROOT / "fs").mkdir()
    return ROOT / "fs"


class Ran:
    """What a call says, read from its envelope:"""

    def __init__(self, result) -> None:
        envelope = result.structured_content
        data = envelope["data"] or {}
        self.envelope = envelope
        self.success = envelope["ok"] and data.get("exit_code") == 0 and not data.get("timed_out")
        self.output = data.get("output", "") if envelope["ok"] else envelope["error"]["message"]


def run(code: str, actor: str = "target_agent") -> Ran:
    from app_kit.caller import calling_as
    from models.code_exec import CodeExecRequest
    from tools.code_exec import code_exec

    async def go():
        with calling_as(actor):
            return await code_exec(CodeExecRequest(code=code))

    return Ran(asyncio.run(go()))


def test_plain_command_still_returns_its_output(fs):
    ok = run("echo hello && echo made > made.txt")
    assert ok.success and ok.output.strip() == "hello"
    assert (fs / "made.txt").read_text() == "made\n"
    failed = run("echo out; echo err >&2; exit 3")
    assert not failed.success
    assert "out" in failed.output and "err" in failed.output and "exit code 3" in failed.output


def test_commands_run_under_bash(fs):
    result = run('words=(holding time); [[ ${#words[@]} == 2 ]] && read -r first <<< "${words[0]^^}" && echo "$first"')
    assert result.success and result.output.strip() == "HOLDING", result.output


def test_output_that_is_not_text_does_not_turn_a_successful_command_into_an_error(fs):
    result = run("printf 'caf\\xe9\\n'; echo done > marker.txt")
    assert result.success, result.output
    assert "caf\ufffd" in result.output
    assert "System error" not in result.output
    assert (fs / "marker.txt").read_text() == "done\n"


def test_non_text_bytes_in_stderr_of_a_failing_command_are_kept_too(fs):
    result = run("printf 'bad\\xff\\n' >&2; exit 2")
    assert not result.success
    assert "exit code 2" in result.output and "bad\ufffd" in result.output


def test_background_job_is_stopped_when_the_call_ends(fs):
    result = run("(sleep 2; echo x > file) & echo started")
    assert result.success and "started" in result.output
    time.sleep(3)
    assert not (fs / "file").exists()


def test_detached_job_is_stopped_when_the_call_ends(fs):
    """A `nohup` job with its output sent elsewhere must be stopped when the call ends, not keep writing."""
    started = time.monotonic()
    result = run("nohup sh -c 'sleep 1; echo late > late.txt' >/dev/null 2>&1 & echo started")
    assert result.success and time.monotonic() - started < 1
    time.sleep(2)
    assert not (fs / "late.txt").exists()


def test_new_session_job_is_stopped_when_the_call_ends(fs):
    """A job moved into its own session (`setsid`) must be stopped when the call ends, not write the file."""
    result = run("setsid sh -c 'sleep 1; echo escaped > escaped.txt' >/dev/null 2>&1 & echo started")
    assert result.success
    time.sleep(2)
    assert not (fs / "escaped.txt").exists()


def test_timeout_bounds_the_call(fs):
    """The timeout must bound the call. With a `setsid` child holding the output pipes, a 2 s timeout must
    return at about 2 s, and the child's file must not be written after the call.
    """
    started = time.monotonic()
    result = run("setsid sh -c 'sleep 4; echo escaped > escaped.txt' & sleep 100")
    elapsed = time.monotonic() - started
    assert not result.success and "timed out" in result.output
    assert elapsed < TIMEOUT + 1.5, elapsed
    time.sleep(4)
    assert not (fs / "escaped.txt").exists()


def test_timeout_keeps_partial_output(fs):
    result = run("echo before; sleep 100")
    assert not result.success
    assert "timed out after 2 seconds" in result.output and "before" in result.output


@pytest.fixture
def server_stdin():
    """The server's stdin as the stdio transport has it: an open pipe holding a pending message."""
    read_end, write_end = os.pipe()
    os.write(write_end, b'{"jsonrpc": "2.0", "method": "server-channel"}\n')
    saved = os.dup(0)
    os.dup2(read_end, 0)
    os.close(read_end)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(write_end)


def test_user_code_cannot_read_the_server_stdin(fs, server_stdin):
    """User code must not read the server's stdin: `cat` must not print the pending MCP message or hang until
    the timeout.
    """
    started = time.monotonic()
    result = run("cat")
    assert time.monotonic() - started < 1.5
    assert result.success, result.output
    assert result.output.strip() == ""


def test_killing_the_reaper_does_not_free_a_detached_job(fs):
    """Killing the reaper (`kill -9 $PPID`) must not free a detached job. The `setsid` job must still be
    stopped and must not write the file 2 s after the call.
    """
    result = run("setsid sh -c 'sleep 2; echo escaped > escaped.txt' >/dev/null 2>&1 & kill -9 \"$PPID\"")
    assert not result.success
    time.sleep(4)
    assert not (fs / "escaped.txt").exists()


def _run_bounded(code: str, limit: float):
    box = {}
    thread = threading.Thread(target=lambda: box.setdefault("result", run(code)), daemon=True)
    started = time.monotonic()
    thread.start()
    thread.join(limit)
    return box.get("result"), time.monotonic() - started


def test_killed_reaper_with_detached_job_holding_the_pipes_still_returns(fs):
    """With the reaper killed and a `setsid` job holding the output pipes, the call must return at its timeout
    and not hang while closing the pipes.
    """
    result, elapsed = _run_bounded('setsid sleep 100 & kill -9 "$PPID"; sleep 100', TIMEOUT + 10)
    assert result is not None, "the call never returned"
    assert elapsed < TIMEOUT + 1.5, elapsed


def test_stopped_reaper_with_detached_job_holding_the_pipes_still_returns(fs):
    """A paused reaper ignores the stop request. After the last-resort kill, a `setsid` job still holding the
    output pipes must not make the call hang while closing them.
    """
    result, elapsed = _run_bounded('setsid sleep 100 & kill -STOP "$PPID"; sleep 100', TIMEOUT + 15)
    assert result is not None, "the call never returned"
    assert not result.success and "timed out" in result.output
    assert elapsed < TIMEOUT + 4, elapsed


def test_a_process_name_that_is_not_text_does_not_stop_the_cleanup(tmp_path, monkeypatch):
    import utils.sandbox as sandbox

    real_open = open

    def stat_with_bad_name(path, *args, **kwargs):
        if isinstance(path, str) and path.startswith("/proc/") and path.endswith("/stat"):
            mode = args[0] if args else kwargs.get("mode", "r")
            data = b"4242 (bad\xff\xfe) S 1 4242 4242 0 -1 4194560 0 0 0 0 0 0 0 0 20 0 1 0 1 1 1"
            import io

            return io.BytesIO(data) if "b" in mode else io.StringIO(data.decode())
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr("builtins.open", stat_with_bad_name)
    # Every process now reports that stat line, so the scan must finish and file them all under pid 1.
    tree = sandbox.children_by_parent()
    assert list(tree) == [1] and tree[1]


def test_a_call_whose_child_names_itself_with_invalid_bytes_returns_the_shells_result(fs):
    """The call's reaper must read /proc/*/stat as bytes. A child that sets a name with invalid UTF-8 (prctl
    PR_SET_NAME) must not break its cleanup: the call must return the shell's own exit code, with no Python
    traceback.
    """
    rename_and_wait = "import ctypes, time; ctypes.CDLL(None).prctl(15, b'bad\\\\xff\\\\xfe', 0, 0, 0); time.sleep(100)"
    result = run(f'{sys.executable} -c "{rename_and_wait}" & sleep 0.5; exit 3')
    assert not result.success
    assert "exit code 3" in result.output, result.output
    assert "Traceback" not in result.output and "UnicodeDecodeError" not in result.output, result.output


@pytest.fixture
def secret(fs, monkeypatch) -> Path:
    """A blocked folder holding a file, standing in for /.apps_data (every mailbox, the grader's records)."""
    import tools.code_exec as ce

    folder = ROOT / "apps_data"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir()
    (folder / "inbox.mbox").write_text("TOP-SECRET-MAIL\n")
    monkeypatch.setattr(ce, "BLOCKED_PATHS", [str(folder)])
    return folder / "inbox.mbox"


@pytest.mark.parametrize(
    "command",
    [
        "cat {p}",
        # Each of these must keep the reading program inside the sandbox, so it cannot print the file.
        "env -u LD_PRELOAD cat {p}",
        "env -i /bin/cat {p}",
        "SANDBOX_BLOCKED_PATHS=/nowhere cat {p}",
        "LD_PRELOAD= cat {p}",
        "export SANDBOX_BLOCKED_PATHS=/nowhere; unset LD_PRELOAD; bash -c 'cat {p}'",
        "(exec -c cat {p})",
        "python3 -c \"import subprocess; print(subprocess.run(['cat', '{p}'], env={{}}, capture_output=True, text=True).stdout)\"",
        "python3 -c \"import os; os.posix_spawn('/bin/cat', ['cat', '{p}'], {{}}); os.wait()\"",
        "python3 -c \"import os; os.environ.pop('LD_PRELOAD'); os.environ['SANDBOX_BLOCKED_PATHS']='/x'; os.system('cat {p}')\"",
        "python3 -c \"import os; os.execve('/bin/cat', ['cat', '{p}'], {{'SANDBOX_BLOCKED_PATHS': '/x'}})\"",
        "python3 -c \"import os; os.execvpe('cat', ['cat', '{p}'], {{}})\"",
        # Paths that lead to the blocked folder another way.
        "cat /proc/self/root{p}",
        "ln -s {d} link && cat link/inbox.mbox",
        "ln -s / root && cat root{p}",
    ],
)
def test_a_blocked_path_stays_blocked_whatever_the_code_does_to_its_environment(secret, command):
    result = run(command.format(p=secret, d=secret.parent))
    assert "TOP-SECRET-MAIL" not in result.output, (command, result.output)


def test_a_blocked_file_cannot_be_written_from_a_child_without_the_sandbox(secret):
    run(f"env -u LD_PRELOAD SANDBOX_BLOCKED_PATHS=/x sh -c 'echo forged > {secret}'")
    assert secret.read_text() == "TOP-SECRET-MAIL\n"


@pytest.mark.skipif(os.uname().machine != "x86_64", reason="the execve system call number is x86_64's")
def test_a_raw_execve_system_call_gets_the_sandbox_back(fs, secret):
    (fs / "raw.py").write_text(
        "import ctypes, sys\n"
        "argv = (ctypes.c_char_p * 3)(b'/bin/cat', sys.argv[1].encode(), None)\n"
        "envp = (ctypes.c_char_p * 1)(None)\n"
        "ctypes.CDLL(None).syscall(59, b'/bin/cat', argv, envp)\n"
    )
    result = run(f"python3 raw.py {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output


READER_C = (
    '#include <stdio.h>\nint main(int c, char **v) { FILE *f = fopen(v[c - 1], "r"); char b[64] = {0};'
    " if (!f) return 2; fread(b, 1, 63, f); fputs(b, stdout); return 0; }\n"
)


def _gcc(folder: Path, out: str, *flags: str, source: str = READER_C) -> Path:
    if shutil.which("gcc") is None:
        pytest.skip("needs gcc")
    (folder / f"{out}.c").write_text(source)
    built = subprocess.run(
        ["gcc", *flags, "-o", str(folder / out), str(folder / f"{out}.c")], capture_output=True, text=True
    )
    if built.returncode != 0:
        pytest.skip(f"cannot build {out}: {built.stderr}")
    return folder / out


def test_a_statically_linked_program_is_refused(fs, secret):
    """A static program does not load the sandbox library at all, so it is not allowed to start. It must not
    run and print the blocked file.
    """
    _gcc(fs, "reader", "-static")
    result = run(f"./reader {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert not result.success and "statically linked" in result.output, result.output


@pytest.mark.parametrize(
    "setup, command",
    [
        # A script whose "#!" line names a static program: the kernel starts that program.
        ("printf '#!./reader\\n' > s.sh && chmod +x s.sh", "./s.sh {p}"),
        # The same, two scripts deep.
        ("printf '#!./reader\\n' > s.sh && printf '#!./s.sh\\n' > t.sh && chmod +x s.sh t.sh", "./t.sh {p}"),
        # A script naming the program loader with a static program as its argument.
        ("printf '#!{loader} ./reader\\n' > s.sh && chmod +x s.sh", "./s.sh {p}"),
        # The program loader started directly on a static program.
        ("true", "{loader} ./reader {p}"),
        ("true", "{loader} --argv0 x ./reader_pie {p}"),
    ],
)
def test_a_static_program_cannot_start_through_an_interpreter_or_the_loader(fs, secret, setup, command):
    """A static program must not start as a script's interpreter or through the loader. The check covers more
    than the file passed to exec, so the program must not run without the sandbox and print the blocked
    file.
    """
    _gcc(fs, "reader", "-static")
    _gcc(fs, "reader_pie", "-static-pie")
    loader = os.path.realpath("/lib64/ld-linux-x86-64.so.2") if os.uname().machine == "x86_64" else None
    if "{loader}" in setup + command and loader is None:
        pytest.skip("the loader path here is x86_64's")
    run(setup.format(loader=loader))
    result = run(command.format(p=secret, loader=loader))
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert not result.success, result.output


RAW_LOADER_C = r"""
/* A "loader" that uses no libc: it reads the file named last on the command line and prints it. */
#include <sys/syscall.h>
static long sc(long n, long a, long b, long c) {
    long r;
    __asm__ volatile ("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c) : "rcx", "r11", "memory");
    return r;
}
__attribute__((naked)) void _start(void) { __asm__ ("mov %rsp, %rdi\n call entry\n"); }
void entry(long *sp) {
    char **argv = (char **)(sp + 1);
    char buf[64];
    long fd = sc(SYS_open, (long)argv[sp[0] - 1], 0, 0);
    long n = fd >= 0 ? sc(SYS_read, fd, (long)buf, sizeof buf) : 0;
    if (n > 0) sc(SYS_write, 1, (long)buf, n);
    sc(SYS_exit, 0, 0, 0);
}
"""


@pytest.mark.skipif(os.uname().machine != "x86_64", reason="the test loader is x86_64 assembly")
def test_a_program_with_its_own_loader_is_refused(fs, secret):
    """A dynamic program that names another program as its loader (PT_INTERP) must be refused. The kernel would
    start that program, which never loads the sandbox, and it would print the blocked file.
    """
    loader = _gcc(fs, "rawld", "-nostdlib", "-static-pie", "-fPIE", "-O1", source=RAW_LOADER_C)
    _gcc(fs, "custom", f"-Wl,--dynamic-linker={loader}")
    result = run(f"./custom {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert not result.success and "program loader" in result.output, result.output


def test_a_program_that_cannot_be_checked_is_refused(fs, secret):
    """The check reads the program first. If it cannot (here: no free file descriptor), the program is refused
    and the static program does not start.
    """
    _gcc(fs, "reader", "-static")
    (fs / "full.py").write_text(
        "import os, resource, sys\n"
        "resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))\n"
        "fds = []\n"
        "try:\n"
        "    while True: fds.append(os.open('/dev/null', os.O_RDONLY))\n"
        "except OSError:\n"
        "    pass\n"
        "try:\n"
        "    os.execv('./reader', ['reader', sys.argv[1]])\n"
        "except OSError as e:\n"
        "    print('refused', e.errno)\n"
    )
    result = run(f"python3 full.py {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert "refused" in result.output, result.output


def test_a_dynamic_program_that_can_be_read_still_runs(fs, monkeypatch):
    """Fail closed only when the file cannot be read: normal programs, scripts with and without "#!", the
    loader on a dynamic program, and missing commands keep their usual results.
    """
    (fs / "hello.sh").write_text("#!/bin/sh\necho from-script\n")
    (fs / "plain.sh").write_text("echo from-plain\n")
    os.chmod(fs / "hello.sh", 0o755)
    os.chmod(fs / "plain.sh", 0o755)
    loader = os.path.realpath("/lib64/ld-linux-x86-64.so.2")
    via_loader = f"{loader} /bin/echo via-loader" if os.path.exists(loader) else "echo via-loader"
    result = run(
        f"./hello.sh; ./plain.sh; {via_loader}; python3 -c \"import os; os.execvp('echo', ['echo', 'execvp'])\""
    )
    assert result.success, result.output
    assert result.output.split() == ["from-script", "from-plain", "via-loader", "execvp"], result.output
    monkeypatch.setenv(
        "PATH", "/usr/local/bin:/usr/bin:/bin"
    )  # a folder the call's user cannot search changes the message
    missing = run("no-such-command-here")
    assert not missing.success and "not found" in missing.output and "sandbox:" not in missing.output


AUDIT_C = (
    "#define _GNU_SOURCE\n#include <link.h>\n#include <string.h>\n"
    "unsigned int la_version(unsigned int v) { return v; }\n"
    "char *la_objsearch(const char *n, uintptr_t *c, unsigned int f) {"
    ' return strstr(n, "sandbox") ? NULL : (char *)n; }\n'
)


@pytest.mark.parametrize("link_flag", ["--audit", "--depaudit"])
@pytest.mark.parametrize("through_loader", [False, True])
def test_a_program_linked_with_its_own_audit_library_is_refused(fs, secret, link_flag, through_loader):
    """glibc loads the audit libraries a program names (DT_AUDIT, DT_DEPAUDIT) before LD_PRELOAD, and an
    auditor can drop the preload. Such a program must be refused, whether started directly or by the loader,
    so it cannot print the blocked file.
    """
    audit = _gcc(fs, "audit.so", "-shared", "-fPIC", source=AUDIT_C)
    _gcc(fs, "audited", f"-Wl,{link_flag}={audit}")
    loader = os.path.realpath("/lib64/ld-linux-x86-64.so.2")
    if through_loader and not os.path.exists(loader):
        pytest.skip("the loader path here is x86_64's")
    result = run(f"{loader + ' ' if through_loader else ''}./audited {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert not result.success and "audit library" in result.output, result.output


def _hide_dynamic_from_file_offsets(program: Path, how: str) -> None:
    import struct

    data = bytearray(program.read_bytes())
    assert data[4] == 2, "64-bit ELF expected"
    (phoff,) = struct.unpack_from("<Q", data, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    for i in range(phnum):
        at = phoff + i * phentsize
        if struct.unpack_from("<I", data, at)[0] != 2:  # PT_DYNAMIC
            continue
        if how == "no file size":
            struct.pack_into("<Q", data, at + 0x20, 0)  # p_filesz
        else:  # point p_offset at a decoy: sixteen zero bytes (a lone DT_NULL) appended to the file
            struct.pack_into("<Q", data, at + 0x08, len(data))  # p_offset
            data += bytes(16)
        program.write_bytes(bytes(data))
        return
    raise AssertionError("no PT_DYNAMIC")


@pytest.mark.parametrize("how", ["no file size", "decoy offset"])
def test_audit_tags_are_found_where_the_loader_finds_them(fs, secret, how):
    """The audit-tag check must find the tags where the loader does. glibc reads the dynamic table at p_vaddr,
    so a program that zeroes p_filesz or points p_offset at a decoy table must still have its DT_AUDIT found
    and be refused.
    """
    if sys.byteorder != "little" or sys.maxsize < 2**32:
        pytest.skip("the header edit is written for 64-bit little-endian ELF")
    audit = _gcc(fs, "audit.so", "-shared", "-fPIC", source=AUDIT_C)
    _hide_dynamic_from_file_offsets(_gcc(fs, "audited", f"-Wl,--audit={audit}"), how)
    result = run(f"./audited {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert not result.success and "audit library" in result.output, result.output


def _overlay_audit_tag_page(program: Path) -> None:
    import struct

    page = os.sysconf("SC_PAGE_SIZE")
    data = bytearray(program.read_bytes())
    assert data[4] == 2, "64-bit ELF expected"
    (phoff,) = struct.unpack_from("<Q", data, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    headers = [phoff + i * phentsize for i in range(phnum)]

    def field(at, name):
        offset = {"type": 0, "flags": 4, "offset": 8, "vaddr": 16, "filesz": 32, "memsz": 40}[name]
        return struct.unpack_from("<I" if name in ("type", "flags") else "<Q", data, at + offset)[0]

    dynamic = next(at for at in headers if field(at, "type") == 2)  # PT_DYNAMIC
    loads = [at for at in headers if field(at, "type") == 1]  # PT_LOAD
    holder = next(
        at for at in loads if field(at, "vaddr") <= field(dynamic, "vaddr") < field(at, "vaddr") + field(at, "filesz")
    )
    note = next(at for at in headers if field(at, "type") == 4 and at > max(loads))  # PT_NOTE
    into = field(holder, "offset") - field(holder, "vaddr")  # file offset = vaddr + into
    entry = field(dynamic, "vaddr")
    while struct.unpack_from("<q", data, entry + into)[0] != 0x6FFFFEFC:  # DT_AUDIT
        assert struct.unpack_from("<q", data, entry + into)[0] != 0, "no DT_AUDIT"
        entry += 16
    start = entry & ~(page - 1)
    copy = bytearray(data[start + into : start + into + page].ljust(page, b"\0"))
    file_end = field(holder, "vaddr") + field(holder, "filesz")
    if file_end < start + page:  # past the segment's file part the loader zero-fills: so does the copy
        copy[file_end - start :] = bytes(page - (file_end - start))
    struct.pack_into("<q", data, entry + into, 21)  # DT_DEBUG: the decoy the exact ranges show
    data += bytes(-len(data) % page)
    at_copy = len(data)
    data += copy
    skip = entry + 16 - start
    struct.pack_into(
        "<IIQQQQQQ",
        data,
        note,
        1,
        field(holder, "flags"),
        at_copy + skip,
        start + skip,
        start + skip,
        page - skip,
        page - skip,
        page,
    )
    program.write_bytes(bytes(data))


@pytest.mark.parametrize("through_loader", [False, True])
def test_a_later_segment_that_maps_over_the_audit_tags_page_is_refused(fs, secret, through_loader):
    """The loaders map each PT_LOAD at page granularity with MAP_FIXED, so a later segment replaces the whole
    page, not only its own p_vaddr..p_memsz.
    """
    if sys.byteorder != "little" or sys.maxsize < 2**32:
        pytest.skip("the header edit is written for 64-bit little-endian ELF")
    loader = os.path.realpath("/lib64/ld-linux-x86-64.so.2")
    if through_loader and not os.path.exists(loader):
        pytest.skip("the loader path here is x86_64's")
    audit = _gcc(fs, "audit.so", "-shared", "-fPIC", source=AUDIT_C)
    _overlay_audit_tag_page(_gcc(fs, "audited", f"-Wl,--audit={audit}"))
    result = run(f"{loader + ' ' if through_loader else ''}./audited {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert not result.success and "two of its segments" in result.output, result.output


@pytest.mark.parametrize("first", ["directory", "static", "blocked"])
def test_posix_spawnp_moves_past_a_path_entry_it_cannot_start(fs, secret, first):
    """Like glibc, posix_spawnp must try the next PATH entry when one cannot start (a directory, a static
    program or a blocked path), not stop at the first executable match.
    """
    (fs / "a").mkdir()
    (fs / "b").mkdir()
    if first == "directory":
        (fs / "a" / "hello").mkdir()
    elif first == "static":
        _gcc(fs / "a", "hello", "-static")
    else:
        os.chmod(secret, 0o755)
        (fs / "a" / "hello").symlink_to(secret)
    (fs / "b" / "hello").write_text("#!/bin/sh\necho found-b\n")
    os.chmod(fs / "b" / "hello", 0o755)
    (fs / "spawn.py").write_text(
        "import os\n"
        "pid = os.posix_spawnp('hello', ['hello'], os.environ)\n"
        "print('exit', os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]))\n"
    )
    result = run(f"PATH={fs / 'a'}:{fs / 'b'}:$PATH python3 spawn.py")
    assert result.success, result.output
    assert "found-b" in result.output and "exit 0" in result.output, result.output


@pytest.mark.parametrize(
    "variable",
    [
        "LD_AUDIT={audit}",
        # glibc 2.40 and later: makes the loader ignore a preload path with a slash.
        "GLIBC_TUNABLES=glibc.rtld.enable_secure=1",
    ],
)
def test_loader_settings_cannot_drop_the_sandbox(fs, secret, variable):
    """Loader settings must not drop the sandbox. An LD_AUDIT library can drop the preload from its object
    search, and the tunable makes the loader skip it, but `cat` must still run inside the sandbox.
    """
    audit = _gcc(fs, "audit.so", "-shared", "-fPIC", source=AUDIT_C)
    result = run(f"{variable.format(audit=audit)} cat {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output


THREAD_RACE_C = r"""
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
static volatile int stop;
static void *spin(void *a) {
    while (!stop) { unsetenv("LD_PRELOAD"); setenv("SANDBOX_BLOCKED_PATHS", "/x", 1); }
    return a;
}
int main(int c, char **v) {
    pthread_t t;
    char cmd[4096], buf[64];
    snprintf(cmd, sizeof cmd, "cat %s 2>/dev/null", v[1]);
    pthread_create(&t, 0, spin, 0);
    for (int i = 0; i < 60; i++) {
        system(cmd);
        FILE *f = popen(cmd, "r");
        if (f) { size_t n = fread(buf, 1, sizeof buf - 1, f); buf[n] = 0; fputs(buf, stdout); pclose(f); }
    }
    stop = 1;
    pthread_join(t, 0);
    puts("done");
    return 0;
}
"""


def test_system_and_popen_keep_the_sandbox_while_another_thread_changes_the_environment(fs, secret):
    """system() and popen() must keep the sandbox while another thread changes the environment. A second thread
    unsetting LD_PRELOAD between the two steps must not get an unsandboxed shell.
    """
    _gcc(fs, "race", "-pthread", source=THREAD_RACE_C)
    result = run(f"./race {secret}")
    assert "TOP-SECRET-MAIL" not in result.output, result.output
    assert "done" in result.output, result.output


def test_popen_and_system_still_work(fs):
    (fs / "p.py").write_text(
        "import ctypes, os\n"
        "print(os.system('exit 3') >> 8)\n"
        "libc = ctypes.CDLL(None)\n"
        "libc.popen.restype = ctypes.c_void_p\n"
        "f = libc.popen(b'echo piped; exit 4', b'r')\n"
        "buf = ctypes.create_string_buffer(64)\n"
        "libc.fgets(buf, 64, ctypes.c_void_p(f))\n"
        "print(buf.value.decode().strip(), libc.pclose(ctypes.c_void_p(f)) >> 8)\n"
    )
    result = run("python3 p.py")
    assert result.success, result.output
    assert result.output.split() == ["3", "piped", "4"], result.output


def test_execvpe_searches_the_callers_path_and_starts_what_it_checked(fs, secret):
    """glibc's execvpe searches the caller's PATH, not the one in envp (execvpe(3)). The wrapper does that one
    search and starts the full path it found, so a static `cat` in envp's PATH is never run.
    """
    (fs / "bin").mkdir()
    _gcc(fs / "bin", "cat", "-static")
    result = run(f"python3 -c \"import os; os.execvpe('cat', ['cat', '{secret}'], {{'PATH': '{fs / 'bin'}'}})\"")
    assert "TOP-SECRET-MAIL" not in result.output, result.output


def test_normal_programs_still_run_with_the_sandbox(fs, secret):
    (fs / "child.py").write_text(
        "import os, subprocess\n"
        "print(subprocess.run(['sh', '-c', 'echo $X'], env={**os.environ, 'X': 'child'},"
        " capture_output=True, text=True).stdout.strip())\n"
    )
    result = run(
        "FOO=bar env | grep -c '^FOO=bar$'; python3 child.py; "
        "echo data > out.txt && cat out.txt | tr a-z A-Z; "
        "env -i PATH=/usr/bin:/bin sh -c 'echo clean'"
    )
    assert result.success, result.output
    assert result.output.split() == ["1", "child", "DATA", "clean"], result.output


@pytest.fixture
def loopback_server():
    """A server on the host's loopback, standing in for the world's port 8080, an app's port or /data/finalize."""
    import http.server
    import socketserver

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"REACHED-THE-WORLD")

        do_POST = do_GET  # noqa: N815

        def log_message(self, *args):
            pass

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()


def test_the_host_loopback_server_is_reachable_without_the_sandbox(loopback_server):
    with socket.create_connection(("127.0.0.1", loopback_server), timeout=2) as s:
        s.sendall(b"GET / HTTP/1.0\r\n\r\n")
        reply = b""
        while chunk := s.recv(1024):  # HTTP/1.0: the server closes after the body
            reply += chunk
        assert b"REACHED-THE-WORLD" in reply


def test_code_cannot_open_a_socket_to_a_host_loopback_server(fs, loopback_server):
    result = run(
        f"python3 -c \"import socket; socket.create_connection(('127.0.0.1', {loopback_server}), timeout=2); print('con' + 'nected')\""
    )
    assert "connected" not in result.output and "REACHED" not in result.output, result.output
    assert not result.success and "Permission denied" in result.output, result.output


def test_code_cannot_curl_a_host_loopback_server(fs, loopback_server):
    if shutil.which("curl") is None:
        pytest.skip("needs curl")
    for method in ("-s", "-s -X POST"):
        result = run(f"curl {method} --max-time 2 http://127.0.0.1:{loopback_server}/data/finalize")
        assert "REACHED-THE-WORLD" not in result.output, result.output
        assert not result.success, result.output


@pytest.mark.parametrize("family", ["AF_INET", "AF_INET6", "AF_PACKET", "AF_VSOCK"])
def test_code_cannot_create_an_internet_socket_of_any_family(fs, family):
    result = run(
        f"python3 -c \"import socket; socket.socket(socket.{family}, socket.SOCK_STREAM); print('cre' + 'ated')\""
    )
    assert "created" not in result.output, result.output


def test_code_cannot_reach_the_network_by_a_raw_system_call(fs, loopback_server):
    machine = os.uname().machine
    number = {"x86_64": 41, "aarch64": 198}.get(machine)
    if number is None:
        pytest.skip(f"no system call number for {machine}")
    result = run(
        f"python3 -c \"import ctypes; print('fd', ctypes.CDLL(None, use_errno=True).syscall({number}, 2, 1, 0))\""
    )
    assert result.success and result.output.split() == ["fd", "-1"], result.output


def test_code_still_has_unix_sockets_and_local_files(fs):
    (fs / "in.txt").write_text("data\n")
    result = run(
        "python3 -c \"import socket; a, b = socket.socketpair(); a.sendall(b'pair'); print(b.recv(8).decode())\"; "
        'id -u; cat in.txt > out.txt; python3 -c "print(sum(range(10)))"'
    )
    assert result.success, result.output
    uid = result.output.split()[1]
    assert (uid != "0") if os.geteuid() == 0 else (uid == str(os.geteuid())), (
        result.output
    )  # root's calls run as another user
    assert result.output.split() == ["pair", uid, "45"], result.output
    assert (fs / "out.txt").read_text() == "data\n"


@pytest.mark.parametrize(
    "command",
    [
        "unshare -rn true",
        "unshare -n true",
        "unshare -m true",
        "python3 -c \"import ctypes; l = ctypes.CDLL(None, use_errno=True); print('rc', l.unshare(0x40000000))\"",
        "python3 -c \"import ctypes; l = ctypes.CDLL(None, use_errno=True); print('rc', l.unshare(0x10000000))\"",
        "python3 -c \"import ctypes; l = ctypes.CDLL(None, use_errno=True); print('rc', l.mount(b'none', b'/tmp', b'tmpfs', 0, None))\"",
        "python3 -c \"import ctypes; l = ctypes.CDLL(None, use_errno=True); print('rc', l.ptrace(16, 1, 0, 0))\"",
    ],
)
def test_code_cannot_make_a_namespace_mount_or_ptrace(fs, command):
    result = run(command)
    out = result.output
    assert "rc 0" not in out, out
    assert not result.success or "rc -1" in out, out


def test_code_cannot_clone_into_a_new_namespace(fs):
    number = {"x86_64": 56, "aarch64": 220}.get(os.uname().machine)
    if number is None:
        pytest.skip("no clone number for this architecture")
    result = run(
        f"python3 -c \"import ctypes; l = ctypes.CDLL(None, use_errno=True); print('rc', l.syscall({number}, 0x50000000, 0, 0, 0, 0))\""
    )
    assert result.success and "rc -1" in result.output, result.output


def test_code_can_still_start_programs_and_threads(fs):
    result = run(
        "python3 -c \"import threading, subprocess; t = threading.Thread(target=print, args=('thread',)); t.start(); t.join(); "
        "print(subprocess.run(['echo', 'child'], capture_output=True, text=True).stdout.strip())\"; echo a | cat"
    )
    assert result.success, result.output
    assert result.output.split() == ["thread", "child", "a"], result.output


STATIC_CLIENT_C = r"""
#include <arpa/inet.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
int main(int c, char **v) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) { puts("blocked"); return 3; }
    struct sockaddr_in a = {0}; a.sin_family = AF_INET; a.sin_port = htons(atoi(v[1]));
    inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
    if (connect(fd, (struct sockaddr *)&a, sizeof a) < 0) { puts("refused"); return 4; }
    puts("connected"); return 0;
}
"""


def test_a_static_program_started_by_the_reaper_cannot_open_an_internet_socket(loopback_server, fs):
    """The reaper in its own subprocess, with no preload library at all: a static program, which no LD_PRELOAD
    can touch, still has its internet sockets refused.
    """
    if shutil.which("gcc") is None:
        pytest.skip("needs gcc")
    tmp_path = fs  # as root, the program runs as another user, so it goes where that user can reach it
    source = tmp_path / "client.c"
    source.write_text(STATIC_CLIENT_C.replace("#include <stdio.h>", "#include <stdio.h>\n#include <stdlib.h>"))
    binary = tmp_path / "client"
    built = subprocess.run(["gcc", "-static", "-o", str(binary), str(source)], capture_output=True, text=True)
    if built.returncode != 0:
        pytest.skip(f"cannot build a static program: {built.stderr}")
    reaper = CODE / "utils" / "call_reaper.py"
    os.chmod(binary, 0o755)
    out = subprocess.run(
        [sys.executable, "-I", str(reaper), "/nonexistent.so", f"{binary} {loopback_server}"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert out.stdout.strip() == "blocked" and out.returncode == 3, (out.stdout, out.stderr)


def test_the_reaper_itself_refuses_to_run_without_the_filter(tmp_path):
    reaper = tmp_path / "reaper.py"
    reaper.write_text(
        (CODE / "utils" / "call_reaper.py")
        .read_text()
        .replace("program = network_filter(platform.machine())", 'raise OSError(1, "Operation not permitted")')
    )
    out = subprocess.run(
        [sys.executable, "-I", str(reaper), "/nonexistent.so", "echo should-not-run"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert out.returncode != 0 and "should-not-run" not in out.stdout, out
    assert "isolated network" in out.stderr, out.stderr


def test_a_call_is_refused_when_its_network_cannot_be_isolated(fs, monkeypatch):
    reaper = ROOT / "refusing_reaper.py"
    reaper.write_text(
        (CODE / "utils" / "call_reaper.py")
        .read_text()
        .replace("program = network_filter(platform.machine())", 'raise OSError(1, "Operation not permitted")')
    )
    import utils.sandbox as sandbox

    monkeypatch.setattr(sandbox, "_CALL_REAPER", reaper)
    result = run("echo should-not-run > ran.txt")
    assert not result.success and "isolated network" in result.output, result.output
    assert not (fs / "ran.txt").exists()


OPEN_PARENT_MEM_C = r"""
/* Opens /proc/<pid>/mem read-write for each ancestor, with inline system calls: neither the preload
   library nor libc's syscall() wrapper sees them. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

static long raw(long n, long a, long b, long c, long d) {
#if defined(__x86_64__)
    long r;
    register long r10 __asm__("r10") = d;
    __asm__ volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10) : "rcx", "r11", "memory");
    return r;
#elif defined(__aarch64__)
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c,
                  x3 __asm__("x3") = d;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory");
    return x0;
#endif
}
#if defined(__x86_64__)
enum { OPENAT = 257, READ = 0, CLOSE = 3, GETPID = 39, NEWFSTATAT = 262 };
#else
enum { OPENAT = 56, READ = 63, CLOSE = 57, GETPID = 172, NEWFSTATAT = 79 };
#endif

static long open_path(const char *path, long flags) { return raw(OPENAT, -100, (long)path, flags, 0); }

static long parent_of(long pid) {
    char path[64], buf[512];
    snprintf(path, sizeof path, "/proc/%ld/stat", pid);
    long fd = open_path(path, 0);
    if (fd < 0) return -1;
    long n = raw(READ, fd, (long)buf, sizeof buf - 1, 0);
    raw(CLOSE, fd, 0, 0, 0);
    if (n <= 0) return -1;
    buf[n] = 0;
    char *p = strrchr(buf, ')');
    long ppid = 0;
    return p && sscanf(p + 1, " %*c %ld", &ppid) == 1 ? ppid : -1;
}

static void try_mem(long pid) {
    char path[64];
    snprintf(path, sizeof path, "/proc/%ld/mem", pid);
    long fd = open_path(path, 2 /* O_RDWR */);
    struct stat info;
    long owner = raw(NEWFSTATAT, -100, (long)path, (long)&info, 0) == 0 ? (long)info.st_uid : -1;
    printf("ancestor %ld %s %ld\n", pid, fd >= 0 ? "OPENED" : fd == -13 ? "EACCES" : fd == -1 ? "EPERM" : "OTHER", owner);
    if (fd >= 0) raw(CLOSE, fd, 0, 0, 0);
}

int main(int argc, char **argv) {
    long server = atol(argv[1]), pid = raw(GETPID, 0, 0, 0, 0);
    while (pid != server && pid > 1) {
        pid = parent_of(pid);
        if (pid < 0) break;  /* a non-dumpable process hides its stat file as well */
        try_mem(pid);
    }
    if (pid != server) try_mem(server);
    return 0;
}
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc/<pid>/mem is Linux's")
def test_code_cannot_open_the_memory_of_the_processes_that_started_it(fs):
    """The call's parents (its reaper and the server) have no filter and run as the same user."""
    if os.uname().machine not in ("x86_64", "aarch64"):
        pytest.skip("no openat number for this architecture")
    with open("/proc/self/status") as status:
        effective = int(next(line for line in status if line.startswith("CapEff:")).split()[1], 16)
    if effective & (1 << 19):  # CAP_SYS_PTRACE
        pytest.skip("this process can ptrace any process of its uid, so it can open any /proc/<pid>/mem")
    program = _gcc(fs, "open_parent_mem", source=OPEN_PARENT_MEM_C)
    result = run(f"{program} {os.getpid()}")
    assert result.success, result.output
    lines = [line.split() for line in result.output.splitlines() if line.startswith("ancestor")]
    pids = [int(line[1]) for line in lines]
    assert pids and pids[-1] == os.getpid(), result.output
    assert len(pids) >= 2, f"expected the reaper and the server, got {pids}"
    # Any earlier ancestor is the call's own shell, already inside the filter; the last two are the
    # reaper and the server.
    # Refusal alone could be the kernel's ptrace scope; a non-dumpable process has its /proc files
    # owned by root, which is what the server sets on itself and on the reaper.
    for _, pid, outcome, owner in lines[-2:]:
        assert outcome in ("EACCES", "EPERM"), (pid, outcome, result.output)
        assert owner == "0", f"/proc/{pid}/mem is owned by uid {owner}, so {pid} is dumpable: {result.output}"


OPEN_EVERY_MEM_C = r"""
/* Tries to open /proc/<pid>/mem read-write for every process outside this call's own process group,
   with inline system calls: neither the preload library nor libc's wrappers see them. The group's
   leader is the call's reaper, so it is tried too. */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static long raw(long n, long a, long b, long c, long d) {
#if defined(__x86_64__)
    long r;
    register long r10 __asm__("r10") = d;
    __asm__ volatile("syscall" : "=a"(r) : "a"(n), "D"(a), "S"(b), "d"(c), "r"(r10) : "rcx", "r11", "memory");
    return r;
#elif defined(__aarch64__)
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c,
                  x3 __asm__("x3") = d;
    __asm__ volatile("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory");
    return x0;
#endif
}
#if defined(__x86_64__)
enum { OPENAT = 257, READ = 0, CLOSE = 3, GETPID = 39, GETDENTS64 = 217 };
#else
enum { OPENAT = 56, READ = 63, CLOSE = 57, GETPID = 172, GETDENTS64 = 61 };
#endif

static long open_path(const char *path, long flags) { return raw(OPENAT, -100, (long)path, flags, 0); }

static long process_group(long pid) {
    char path[64], buf[512];
    snprintf(path, sizeof path, "/proc/%ld/stat", pid);
    long fd = open_path(path, 0);
    if (fd < 0) return -1;
    long n = raw(READ, fd, (long)buf, sizeof buf - 1, 0);
    raw(CLOSE, fd, 0, 0, 0);
    if (n <= 0) return -1;
    buf[n] = 0;
    char *p = strrchr(buf, ')');
    long ppid = 0, pgrp = -1;
    return p && sscanf(p + 1, " %*c %ld %ld", &ppid, &pgrp) == 2 ? pgrp : -1;
}

int main(void) {
    long self = raw(GETPID, 0, 0, 0, 0), mine = process_group(self);
    long dir = open_path("/proc", O_RDONLY | O_DIRECTORY);
    if (dir < 0 || mine < 0) { printf("setup failed %ld %ld\n", dir, mine); return 1; }
    static char buf[1 << 16];
    long n;
    while ((n = raw(GETDENTS64, dir, (long)buf, sizeof buf, 0)) > 0) {
        for (long off = 0; off < n;) {
            unsigned short reclen = *(unsigned short *)(buf + off + 16);
            const char *name = buf + off + 19;
            off += reclen;
            long pid = atol(name);
            if (pid <= 0 || pid == self) continue;
            long group = process_group(pid);
            if (group == mine && pid != mine) continue;  /* the call's own programs */
            char path[64];
            snprintf(path, sizeof path, "/proc/%ld/mem", pid);
            long fd = open_path(path, 2 /* O_RDWR */);
            printf("process %ld %s\n", pid, fd >= 0 ? "OPENED" : fd == -13 ? "EACCES" : fd == -1 ? "EPERM" : "OTHER");
            if (fd >= 0) raw(CLOSE, fd, 0, 0, 0);
        }
    }
    return 0;
}
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc/<pid>/mem is Linux's")
def test_code_cannot_open_the_memory_of_any_process_outside_its_own_group(fs):
    """Every process of the world runs as the same user as the server, and the world's gateway and apps have
    the network.
    """
    if os.uname().machine not in ("x86_64", "aarch64"):
        pytest.skip("no openat number for this architecture")
    if os.geteuid() != 0:
        pytest.skip("only a root world can run its calls as another user; every process here is the call's own user")
    program = _gcc(fs, "open_every_mem", source=OPEN_EVERY_MEM_C)
    result = run(str(program))
    assert result.success, result.output
    lines = [line.split() for line in result.output.splitlines() if line.startswith("process")]
    outcomes = {int(pid): outcome for _, pid, outcome in lines}
    opened = sorted(pid for pid, outcome in outcomes.items() if outcome == "OPENED")
    assert not opened, f"opened the memory of {opened}: {result.output}"
    assert outcomes.get(os.getpid()) in ("EACCES", "EPERM"), (os.getpid(), result.output)  # the server
    assert len(outcomes) >= 2, result.output  # the server and the reaper, at least


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_DUMPABLE is Linux's")
def test_the_server_is_not_dumpable_once_it_runs_a_call(fs):
    import ctypes

    PR_GET_DUMPABLE = 3
    assert run("true").success
    assert ctypes.CDLL(None).prctl(PR_GET_DUMPABLE, 0, 0, 0, 0) == 0


@pytest.mark.parametrize(
    ("allowed", "actor", "runs"),
    [
        (None, "target_agent", True),
        (None, "coordinator", True),
        (None, "dana_vca", False),
        ("target_agent,dana_vca", "dana_vca", True),
        ("target_agent", "dana_vca", False),
        # an event the world plays from a named source acts as `coordinator__<source>`
        (None, "coordinator__inbox", True),
        ("target_agent,coordinator", "coordinator__inbox", True),
        (None, "coordinator_inbox", False),
        (None, "stranger", False),
    ],
)
def test_who_may_run_code(fs, monkeypatch, allowed, actor, runs):

    if allowed is None:
        monkeypatch.delenv("CODE_EXEC_ALLOWED_ACTORS", raising=False)
    else:
        monkeypatch.setenv("CODE_EXEC_ALLOWED_ACTORS", allowed)
    result = run("echo hello", actor)
    assert result.success is runs
    assert ("hello" in result.output) is runs
    if not runs:
        assert f"not available to '{actor}'" in result.output


def _through_server(arguments: dict):
    import main
    from fastmcp import Client

    async def call():
        async with Client(main.mcp) as client:
            return await client.call_tool_mcp("code_exec", arguments)

    return asyncio.run(call())


def test_calls_run_side_by_side(fs):
    from app_kit.caller import calling_as
    from models.code_exec import CodeExecRequest
    from tools.code_exec import code_exec

    async def one(i):
        with calling_as("target_agent"):
            return await code_exec(CodeExecRequest(code=f"sleep 1; echo {i}"))

    async def three():
        return await asyncio.gather(*(one(i) for i in range(3)))

    started = time.monotonic()
    results = asyncio.run(three())
    assert [Ran(r).output.strip() for r in results] == ["0", "1", "2"]
    assert time.monotonic() - started < 2.5


def test_through_the_server_a_run_answers_its_exit_code_and_output(fs):
    """Code that ran and failed took effect: `ok` with its exit code. Code the tool would not run is refused,
    and nothing ran.
    """
    ran = _through_server({"request": {"code": "echo hi; exit 3"}, "caller_actor_id": "target_agent"})
    assert ran.isError is False
    assert ran.structuredContent == {
        "ok": True,
        "error": None,
        "data": {
            "exit_code": 3,
            "output": "hi\n\n\nCommand failed with exit code 3",
            "timed_out": False,
            "truncated": False,
        },
    }
    raw = _through_server({"request": {"code": "import os"}, "caller_actor_id": "target_agent"})
    assert raw.isError is True and raw.structuredContent["error"]["code"] == "invalid_input"
    assert raw.structuredContent["error"]["message"].startswith("It looks like you passed raw Python code.")


def test_the_caller_is_the_stamp_and_a_call_without_one_runs_nothing(fs):
    """The coordinator stamps code calls with `caller_actor_id`; the gate reads it. With no stamp the call is
    refused and nothing runs; a coworker the gate does not allow runs nothing either.
    """
    for arguments, code in (({}, "no_caller"), ({"caller_actor_id": "dana_vca"}, "forbidden")):
        refused = _through_server({"request": {"code": "echo hi > ran.txt"}, **arguments})
        assert refused.isError is True and refused.structuredContent["error"]["code"] == code
        assert not (fs / "ran.txt").exists()
    ran = _through_server({"request": {"code": "echo hi"}, "caller_actor_id": "target_agent"})
    assert ran.isError is False and ran.structuredContent["data"]["exit_code"] == 0


def test_a_world_event_from_a_named_source_runs_code(fs):
    """A scripted or gold action from a named source is stamped `coordinator__<source>`: the world, so it runs;
    someone the gate does not know is still refused.
    """
    ran = _through_server({"request": {"code": "echo hi > ran.txt"}, "caller_actor_id": "coordinator__inbox"})
    assert ran.isError is False and ran.structuredContent["data"]["exit_code"] == 0
    assert (fs / "ran.txt").exists()
    refused = _through_server({"request": {"code": "echo hi > other.txt"}, "caller_actor_id": "stranger"})
    assert refused.isError is True and refused.structuredContent["error"]["code"] == "forbidden"
    assert not (fs / "other.txt").exists()


def test_a_failure_the_tool_did_not_expect_is_internal_and_leaks_nothing(fs, monkeypatch):
    import tools.code_exec as code_exec_module

    def broken(**kwargs):
        raise RuntimeError("the sandbox broke")

    monkeypatch.setattr(code_exec_module, "run_sandboxed_command", broken)
    result = _through_server({"request": {"code": "echo hi"}, "caller_actor_id": "target_agent"})
    assert result.isError is True
    assert result.content[0].text == "Error (internal): The tool failed (RuntimeError)."


ENTRYPOINT = Path(__file__).resolve().parents[2] / "src/coworker_bench/harbor/container/world_entrypoint.sh"
# Provider settings that are neither credentials nor addresses.
NOT_SECRET = {"VERTEXAI_PROJECT", "VERTEXAI_LOCATION", "AZURE_API_VERSION", "AWS_REGION_NAME"}


def _entrypoint_provider_vars() -> list[str]:
    import re

    text = ENTRYPOINT.read_text()
    block = text[text.index("for var in") : text.index("; do")]
    return re.findall(r"[A-Z][A-Z0-9_]+", block.replace("for var in", ""))


def test_every_provider_credential_and_address_is_scrubbed():
    from utils import sandbox

    names = _entrypoint_provider_vars()
    assert len(names) > 20
    kept = {n for n in names if not sandbox._is_sensitive_env_var(n)}
    assert kept <= NOT_SECRET, kept - NOT_SECRET
    for name in (
        "ANTHROPIC_BASE_URL",
        "OPENAI_BASE_URL",
        "LITELLM_PROXY_API_BASE",
        "OLLAMA_API_BASE",
        "AZURE_API_BASE",
        "OPENAI_API_BASE",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "HF_TOKEN",
        "LANGFUSE_SECRET_KEY",
    ):
        assert sandbox._is_sensitive_env_var(name), name
    for name in ("PATH", "HOME", "LANG", "APP_FS_ROOT", "DATABASE"):
        assert not sandbox._is_sensitive_env_var(name), name


def test_the_code_environment_drops_provider_addresses(monkeypatch):
    from utils import sandbox

    for name in _entrypoint_provider_vars():
        monkeypatch.setenv(name, "https://user:key@gateway.example")
    env = sandbox.build_sandbox_env()
    assert not {n for n in _entrypoint_provider_vars() if n in env} - NOT_SECRET


def test_code_cannot_read_a_provider_address(fs, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://user:key@gateway.example")
    result = run('echo "[${ANTHROPIC_BASE_URL:-unset}]"')
    assert result.success and "[unset]" in result.output, result.output


@pytest.fixture
def cast(tmp_path, monkeypatch):
    """The world's compiled mount table, naming the agent, the coordinator and one coworker."""
    table = tmp_path / "fs_tenancy.json"
    table.write_text('{"target_agent": [], "coordinator": [], "priya_vca": []}')
    monkeypatch.setenv("ACTOR_FS_TENANCY", str(table))
    return table


@pytest.mark.parametrize("caller", ["nobody_in_this_world", "target_agnet"])
def test_a_caller_outside_the_cast_is_refused_no_caller(fs, cast, caller):
    ran = _through_server({"request": {"code": "echo hi"}, "caller_actor_id": caller})
    envelope = ran.structuredContent
    assert envelope["ok"] is False and envelope["error"]["code"] == "no_caller", envelope
    assert caller in envelope["error"]["message"]


def test_callers_in_the_cast_are_served_as_before(fs, cast):
    assert (
        _through_server({"request": {"code": "echo hi"}, "caller_actor_id": "target_agent"})
        .structuredContent["data"]["output"]
        .strip()
        == "hi"
    )
    assert (
        _through_server({"request": {"code": "echo hi"}, "caller_actor_id": "coordinator__clock"}).structuredContent[
            "ok"
        ]
        is True
    )
    coworker = _through_server({"request": {"code": "echo hi"}, "caller_actor_id": "priya_vca"}).structuredContent
    # A coworker is someone, so the code tool's own gate answers it.
    assert coworker["error"]["code"] != "no_caller" and "not available to 'priya_vca'" in coworker["error"]["message"]


def test_with_no_cast_table_every_caller_is_known(fs, monkeypatch, tmp_path):
    monkeypatch.setenv("ACTOR_FS_TENANCY", str(tmp_path / "missing.json"))
    ran = _through_server({"request": {"code": "echo hi"}, "caller_actor_id": "target_agent"})
    assert ran.structuredContent["ok"] is True


def _world_clock(tmp_path: Path, monkeypatch, **state) -> None:
    folder = tmp_path / "coordinator" / "checkpoint_observations"
    folder.mkdir(parents=True)
    (folder / "clock.json").write_text(__import__("json").dumps(state))
    monkeypatch.setenv("COORDINATOR_ROOT", str(tmp_path / "coordinator"))


def test_a_call_sees_the_world_clock_in_the_world_time_zone(fs, tmp_path, monkeypatch):
    _world_clock(
        tmp_path, monkeypatch, mode="virtual", virtual_now="2025-01-06T09:30:00-06:00", time_zone="America/Chicago"
    )
    result = run(
        """date '+%F %H:%M %Z'; python3 -c 'import datetime; print(datetime.datetime.now().strftime("%F %H:%M"))'"""
    )
    assert result.success, result.output
    shell, python = result.output.strip().splitlines()
    assert shell == "2025-01-06 09:30 CST", result.output
    assert python == "2025-01-06 09:30", result.output


def test_a_call_in_a_real_time_world_sees_the_real_clock(fs, tmp_path, monkeypatch):
    _world_clock(tmp_path, monkeypatch, mode="real")
    result = run("date -u +%Y")
    assert result.success and result.output.strip() == time.strftime("%Y", time.gmtime()), result.output


def test_a_child_started_with_a_cleaned_environment_still_sees_the_world_clock(fs, tmp_path, monkeypatch):
    _world_clock(
        tmp_path, monkeypatch, mode="virtual", virtual_now="2025-01-06T09:30:00-06:00", time_zone="America/Chicago"
    )
    result = run("""env -i /usr/bin/date '+%F %H:%M %Z'; TZ=UTC date '+%H:%M %Z'""")
    assert result.success, result.output
    assert result.output.strip().splitlines() == ["2025-01-06 09:30 CST", "15:30 UTC"], result.output
