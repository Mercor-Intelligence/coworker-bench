import os
import re

import anyio.to_thread
from app_kit.caller import is_world_actor, require_actor_id
from app_kit.tool import Refusal, kit_tool
from loguru import logger
from models.code_exec import (
    CodeExecRequest,
    CodeRun,
)
from utils.sandbox import (
    DEFAULT_LIBRARY_PATH,
    run_sandboxed_command,
    verify_sandbox_library_available,
)

MAX_OUTPUT_SIZE = 100_000
MAX_HTML_OUTPUT_SIZE = 2_000
_HTML_PATTERN = re.compile(r"<(!DOCTYPE|html|head|body|div|script|style)\b", re.IGNORECASE)


def _looks_like_html(text: str) -> bool:
    return bool(_HTML_PATTERN.search(text[:1000]))


def _cut_output(text: str) -> tuple[str, bool]:
    """Truncate oversized output, with a smaller limit for HTML; also says whether it cut."""
    if not text:
        return text, False
    limit = MAX_HTML_OUTPUT_SIZE if _looks_like_html(text) else MAX_OUTPUT_SIZE
    if len(text) <= limit:
        return text, False
    return (text[:limit] + f"\n\n[output truncated — {len(text):,} chars total, showing first {limit:,}]"), True


def _sanitize_output(text: str) -> str:
    return _cut_output(text)[0]


def _ran(output: str, *, exit_code: int | None, timed_out: bool = False) -> CodeRun:
    text, truncated = _cut_output(output)
    return CodeRun(exit_code=exit_code, output=text, timed_out=timed_out, truncated=truncated)


FS_ROOT = os.getenv("APP_FS_ROOT", "/filesystem")
CODE_EXEC_COMMAND_TIMEOUT = os.getenv("CODE_EXEC_COMMAND_TIMEOUT", "300")

# Who may run code when CODE_EXEC_ALLOWED_ACTORS is unset. Must equal `_CODE_PRIVILEGED` in compiler/apps.py,
# which this app cannot import.
_DEFAULT_ALLOWED_ACTORS = frozenset({"target_agent", "coordinator"})


def _code_exec_denied() -> str | None:
    """The refusal text for a caller not in CODE_EXEC_ALLOWED_ACTORS, or None if it may run code.

    Unset means only the target agent and the coordinator, so a missing variable never opens code execution
    to everyone. World actors always may. Coworkers are denied by default: their code would run in the
    shared /filesystem, leaking across tenants."""
    raw = os.getenv("CODE_EXEC_ALLOWED_ACTORS")
    if raw is None:
        allowed = _DEFAULT_ALLOWED_ACTORS
    else:
        allowed = {a.strip() for a in raw.split(",") if a.strip()}
    actor = require_actor_id()
    if is_world_actor(actor) or actor in allowed:
        return None
    return (
        f"Code execution is not available to '{actor}'. Per-actor code execution for coworkers is "
        "not yet supported (no per-actor code sandbox exists), so code execution is restricted to the "
        "primary agent. If you need a computation done, ask the person who owns this work."
    )


SANDBOX_LIBRARY_PATH = os.getenv("SANDBOX_LIBRARY_PATH", DEFAULT_LIBRARY_PATH)
# Hidden from run code. /proc would expose /proc/self/environ and reach blocked paths through /proc/self/root;
# /sys would disclose system configuration.
BLOCKED_PATHS = ["/app", "/.apps_data", "/proc", "/sys"]


def verify_sandbox_available() -> None:
    """Raise RuntimeError if the sandbox_fs.so library is missing. Call at server startup, not import."""
    verify_sandbox_library_available(SANDBOX_LIBRARY_PATH)


@kit_tool(data=CodeRun)
async def code_exec(request: CodeExecRequest) -> CodeRun:
    """Run a shell command and return what it printed. Pass the command as code (for example, 'ls -la'). To run Python, use 'python -c "your_code"', or write a script file and run it. Do not pass Python code on its own."""
    # Async so the kit does not queue it: a command may run for minutes, and agent and world calls run side by side.
    try:
        # The caller is read here, where the call context lives, before the work moves to a thread.
        denied = _code_exec_denied()
        return await anyio.to_thread.run_sync(_code_exec, request, denied)
    except Refusal:
        raise
    except Exception as exc:
        raise Refusal("internal", f"The tool failed ({type(exc).__name__}).") from exc


def _code_exec(request: CodeExecRequest, denied: str | None) -> CodeRun:
    if denied is not None:
        raise Refusal("forbidden", denied)
    if request.code is None:
        raise Refusal(
            "invalid_input",
            "code is required: the command to run.",
            field="request.code",
        )

    code_stripped = request.code.strip()

    def looks_like_python_import(code: str) -> bool:
        """`import` is also the ImageMagick screenshot command (`import -window root a.png`); tell the two apart."""
        if not code.startswith("import "):
            return False
        rest = code[7:].strip()
        if rest.startswith("-") or "/" in rest.split()[0] if rest else False:
            return False
        first_word = rest.split()[0] if rest else ""
        file_extensions = ("png", "jpg", "jpeg", "gif", "bmp", "tiff", "webp", "pdf", "ps", "eps")
        return not ("." in first_word and first_word.rsplit(".", 1)[-1].lower() in file_extensions)

    python_indicators = (
        looks_like_python_import(code_stripped),
        code_stripped.startswith("from "),
        code_stripped.startswith("def "),
        code_stripped.startswith("class "),
        code_stripped.startswith("async def "),
        code_stripped.startswith("@"),
    )
    if any(python_indicators):
        raise Refusal(
            "invalid_input",
            (
                "It looks like you passed raw Python code. This tool executes shell "
                "commands, not Python directly. To run Python:\n"
                "• One-liner: python -c 'your_code_here'\n"
                "• Multi-line: Write to file first, then run:\n"
                "  cat > script.py << 'EOF'\n"
                "  your_code\n"
                "  EOF && python script.py"
            ),
            field="request.code",
        )

    try:
        timeout_value = int(CODE_EXEC_COMMAND_TIMEOUT)
    except ValueError as exc:
        error_msg = f"Invalid timeout value: {CODE_EXEC_COMMAND_TIMEOUT}"
        logger.error(error_msg)
        raise Refusal("unavailable", f"Configuration error: {error_msg}") from exc

    try:
        result = run_sandboxed_command(
            command=request.code,
            timeout=timeout_value,
            working_dir=FS_ROOT,
            blocked_paths=BLOCKED_PATHS,
            library_path=SANDBOX_LIBRARY_PATH,
        )

        if result.timed_out:
            logger.error(f"Command timed out after {timeout_value} seconds")
            output = f"Command execution timed out after {timeout_value} seconds"
            if result.stdout or result.stderr:
                output += "\n\nPartial output before timeout:"
                if result.stdout:
                    output += f"\nStdout:\n{result.stdout}"
                if result.stderr:
                    output += f"\nStderr:\n{result.stderr}"
            return _ran(output, exit_code=None, timed_out=True)

        if result.error:
            logger.error(f"Error running command: {result.error}")
            output = f"System error: {result.error}"
            if result.stdout or result.stderr:
                output += "\n\nOutput before error:"
                if result.stdout:
                    output += f"\nStdout:\n{result.stdout}"
                if result.stderr:
                    output += f"\nStderr:\n{result.stderr}"
            # The command did not run, so this is a refusal, not a failed run.
            raise Refusal("unavailable", _sanitize_output(output))

        if result.return_code != 0:
            logger.error(f"Command failed with exit code {result.return_code}")
            output = result.stdout if result.stdout else ""
            if result.stderr:
                output += f"\nError output:\n{result.stderr}"
            return _ran(
                f"{output}\n\nCommand failed with exit code {result.return_code}",
                exit_code=result.return_code,
            )

        output = result.stdout or ""
        if result.stderr:
            stderr_stripped = result.stderr.strip()
            if stderr_stripped:
                if output.strip():
                    output = f"{output.rstrip()}\n\nStderr output:\n{stderr_stripped}"
                else:
                    output = stderr_stripped

        return _ran(output, exit_code=0)
    except FileNotFoundError:
        error_msg = f"Working directory not found: {FS_ROOT}"
        logger.error(error_msg)
        raise Refusal("unavailable", f"Configuration error: {error_msg}") from None
    except OSError as e:
        error_msg = f"OS error when executing command: {e}"
        logger.error(error_msg)
        raise Refusal("unavailable", f"System error: {error_msg}") from None
