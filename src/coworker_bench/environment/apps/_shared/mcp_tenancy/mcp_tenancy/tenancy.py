# pyright: reportMissingImports=false
"""Per-actor filesystem mount tables: which physical roots an actor sees, and under which virtual prefixes.

A virtual path resolves by longest-prefix match over the actor's mounts, then the containment and symlink check from `mcp_actor`, rooted at that mount. A path no mount claims is not found, so a non-member never reaches another tenant's files. Redaction maps every mount's physical root back to its virtual prefix.

`ACTOR_FS_TENANCY` must name a readable JSON mount table; a missing or malformed one raises `TenancyConfigError`, and apps call `require_table()` at startup so a bad world fails to boot.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp_actor import paths as actor_paths

# Re-exported so façades never import mcp_actor directly.
ActorPathError = actor_paths.ActorPathError
ActorIdError = actor_paths.ActorIdError

TENANCY_ENV = "ACTOR_FS_TENANCY"


class TenancyConfigError(RuntimeError):
    """The mount table is missing, unreadable or malformed."""


@dataclass(frozen=True)
class Mount:
    """One virtual prefix bound to one physical root for an actor. `mode` is reserved and not enforced."""

    prefix: str  # virtual mount path the actor sees, e.g. "/filesystem" or "/home"
    physical: str  # absolute in-container physical root
    mode: str = "rw"  # "rw" | "ro" (reserved; not yet enforced)


# Cached by (path, mtime_ns) so a re-compiled world is picked up without a restart.
_cache: dict[str, Any] = {"key": None, "table": None}


def _norm_prefix(p: str) -> str:
    p = str(p or "/").strip()
    if p in ("", "/"):
        return "/"
    return "/" + p.strip("/")


def _load_table() -> dict[str, list[Mount]]:
    path = os.environ.get(TENANCY_ENV)
    if not path:
        raise TenancyConfigError(f"{TENANCY_ENV} is not set; it must name the per-actor mount table (a JSON file)")
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError as exc:
        raise TenancyConfigError(f"{TENANCY_ENV}={path} cannot be read: {exc}") from exc
    key = (path, mtime)
    if _cache["key"] == key:
        return _cache["table"]
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise TenancyConfigError(f"{TENANCY_ENV}={path} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise TenancyConfigError(f"{TENANCY_ENV}={path} must hold an object keyed by actor id")
    table: dict[str, list[Mount]] = {}
    for actor_id, mounts in raw.items():
        parsed: list[Mount] = []
        for m in mounts or []:
            try:
                parsed.append(
                    Mount(
                        prefix=_norm_prefix(m["prefix"]),
                        physical=str(Path(m["physical"]).absolute()),
                        mode=m.get("mode", "rw"),
                    )
                )
            except (KeyError, TypeError, AttributeError) as exc:
                raise TenancyConfigError(
                    f"{TENANCY_ENV}={path}: actor {actor_id!r} has a mount without prefix and physical"
                ) from exc
        table[actor_id] = parsed
    _cache["key"] = key
    _cache["table"] = table
    return table


def require_table() -> None:
    """Load the mount table now, raising ``TenancyConfigError`` if it is missing or malformed.
    Apps call this at startup."""
    _load_table()


def current_actor_id() -> str:
    """The actor making this call: the bearer's actor, or the target agent when no bearer was sent."""
    return actor_paths.get_current_actor_id()


@contextlib.contextmanager
def acting_as(actor_id: str | None):
    """Resolve paths as ``actor_id`` inside the block, as ``TenancyMiddleware`` does for a call's
    bearer. For an app that learns the caller another way (mail reads the coordinator's stamp). The id
    is validated first; None binds nothing, so the bearer or the target agent applies."""
    if not actor_id:
        yield
        return
    token = actor_paths._current_actor_id.set(actor_paths.validate_actor_id(actor_id))
    try:
        yield
    finally:
        actor_paths._current_actor_id.reset(token)


def mounts_for_actor(actor_id: str) -> list[Mount]:
    """This actor's mounts; an actor absent from the table has none, so every path is not found."""
    return _load_table().get(actor_id, [])


def active_filesystem_root() -> str:
    """The physical root of the actor's `/` mount, else its shortest-prefix mount; raises ActorPathError with no mounts."""
    actor_id = actor_paths.get_current_actor_id()
    mounts = mounts_for_actor(actor_id)
    catch = [m for m in mounts if m.prefix == "/"]
    if catch:
        return catch[0].physical
    if mounts:
        return min(mounts, key=lambda m: len(m.prefix)).physical
    raise ActorPathError(f"Actor {actor_id!r} has no filesystem mounts")


def _active_mounts(root: str | os.PathLike[str] | None) -> list[Mount] | None:
    """The mounts to resolve against, or None when an explicit `root` pins mcp_actor's single-root rules."""
    if root is not None:
        return None
    return mounts_for_actor(actor_paths.get_current_actor_id())


def _select_mount(path: str | None, mounts: list[Mount]) -> tuple[Mount, str] | None:
    """Longest-prefix match: (mount, remainder below it), or None. Accepts virtual paths and already-physical paths."""
    raw = "" if not path or path == "/" else str(path)

    if raw and os.path.isabs(raw):
        for m in sorted(mounts, key=lambda mm: len(mm.physical), reverse=True):
            phys = str(Path(m.physical).absolute())
            for base in dict.fromkeys((phys, str(Path(phys).resolve()))):
                rel = os.path.relpath(raw, base)
                if rel == ".":
                    return (m, "")
                if not rel.startswith(".." + os.sep) and rel != "..":
                    return (m, rel)

    v = _norm_prefix(raw) if raw else "/"
    best: tuple[Mount, str] | None = None
    for m in mounts:
        pfx = m.prefix.rstrip("/")
        if m.prefix == "/":
            remainder = v.lstrip("/")
        elif v == m.prefix:
            remainder = ""
        elif v.startswith(pfx + "/"):
            remainder = v[len(pfx) + 1 :]
        else:
            continue
        if best is None or len(m.prefix) > len(best[0].prefix):
            best = (m, remainder)
    return best


def resolve_virtual_path(
    path: str | None,
    *,
    root: str | os.PathLike[str] | None = None,
    check_exists: bool = False,
    must_be_file: bool = False,
    must_be_dir: bool = False,
) -> str:
    """Resolve an agent-facing path to a physical path within the active actor's mounts, with mcp_actor's containment checks applied per mount."""
    mounts = _active_mounts(root)
    if mounts is None:
        return actor_paths.resolve_virtual_path(
            path,
            root=root,
            check_exists=check_exists,
            must_be_file=must_be_file,
            must_be_dir=must_be_dir,
        )
    sel = _select_mount(path, mounts)
    if sel is None:
        raise FileNotFoundError(f"Path does not exist: {path}")
    mount, remainder = sel
    return actor_paths.resolve_virtual_path(
        remainder,
        root=mount.physical,
        check_exists=check_exists,
        must_be_file=must_be_file,
        must_be_dir=must_be_dir,
    )


def is_path_within_active_root(
    path: str | os.PathLike[str],
    *,
    root: str | os.PathLike[str] | None = None,
) -> bool:
    mounts = _active_mounts(root)
    if mounts is None:
        return actor_paths.is_path_within_active_root(path, root=root)
    resolved = Path(path).resolve()
    for m in mounts:
        try:
            resolved.relative_to(Path(m.physical).resolve())
            return True
        except ValueError:
            continue
    return False


def virtual_path_from_physical(
    path: str | os.PathLike[str],
    *,
    root: str | os.PathLike[str] | None = None,
) -> str:
    """Physical path to its virtual form; a path outside every mount is hidden, never returned verbatim.

    When mounts share a physical root, the most specific virtual prefix wins, so `/filesystem/x` is not reported as `/x`."""
    mounts = _active_mounts(root)
    if mounts is None:
        return actor_paths.virtual_path_from_physical(path, root=root)
    resolved = Path(path).resolve()
    ordered = sorted(mounts, key=lambda mm: (len(mm.physical), len(mm.prefix)), reverse=True)
    for m in ordered:
        try:
            rel = resolved.relative_to(Path(m.physical).resolve())
        except ValueError:
            continue
        if str(rel) == ".":
            return m.prefix
        base = "" if m.prefix == "/" else m.prefix.rstrip("/")
        return f"{base}/{rel.as_posix()}"
    return actor_paths.OUTSIDE_ACTOR_ROOT


# A path can be swapped for a symlink after `resolve_virtual_path` checks it, and the app runs as root. These
# functions open a resolved path one folder at a time from its mount root without following any symlink, so a
# symlink that appears after the check fails with `ActorPathError`.
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
# Folders on the way are opened only to look inside them.
_O_WALK = getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY


def _symlink_swapped(path: str) -> ActorPathError:
    return ActorPathError(f"Path resolves outside actor filesystem root: {path!r} changed into a symlink")


def _inside(path: str, base: str) -> bool:
    rel = os.path.relpath(path, base)
    return rel != os.pardir and not rel.startswith(os.pardir + os.sep)


def _root_for(path: str, root: str | os.PathLike[str] | None) -> str:
    """The physical root of the caller's mount that holds `path` (the deepest one), or `root`."""
    if root is not None:
        return str(Path(root).absolute())
    best: str | None = None
    for m in mounts_for_actor(actor_paths.get_current_actor_id()):
        phys = str(Path(m.physical).absolute())
        if any(_inside(path, base) for base in (phys, str(Path(phys).resolve()))) and (
            best is None or len(phys) > len(best)
        ):
            best = phys
    if best is None:
        raise ActorPathError(f"Path resolves outside actor filesystem root: {path!r}")
    return best


def _parts_under(root_real: str, target: str, path: str) -> list[str]:
    """`target`'s names below `root_real`; `ActorPathError` when it is not below it."""
    if not _inside(target, root_real):
        raise ActorPathError(f"Path resolves outside actor filesystem root: {path!r}")
    rel = os.path.relpath(target, root_real)
    return [] if rel == os.curdir else rel.split(os.sep)


def _open_no_follow(name: str, flags: int, mode: int, dir_fd: int, path: str) -> int:
    try:
        return os.open(name, flags | os.O_NOFOLLOW | _O_CLOEXEC, mode, dir_fd=dir_fd)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            with contextlib.suppress(OSError):
                if stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
                    raise _symlink_swapped(path) from None
        raise


def _open_folder(root_real: str, parts: list[str], path: str, *, create: bool = False) -> int:
    """A descriptor for the folder `root_real/parts`, reached without following a symlink.

    When one of the names on the way is a file, raises NotADirectoryError whose message is
    "<that file> is a file, not a folder", the file named as the caller sees it, never by its
    place on the host. An app can refuse the call with that message."""
    fd = os.open(root_real, _O_WALK | _O_CLOEXEC)
    try:
        for depth, name in enumerate(parts, start=1):
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(name, dir_fd=fd)
            try:
                child = _open_no_follow(name, _O_WALK, 0, fd, path)
            except NotADirectoryError:
                blocked = virtual_path_from_physical(os.path.join(root_real, *parts[:depth]))
                raise NotADirectoryError(f"{blocked} is a file, not a folder") from None
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _parent_in_root(path: str | os.PathLike[str], root) -> tuple[str, list[str], str]:
    """(root, the parent folder's names below it, the last name) for a path whose last name is used
    as it is, never resolved: the entry itself is replaced or removed, as `os.replace` and
    `os.remove` do."""
    path = os.path.abspath(path)
    root_real = os.path.realpath(_root_for(path, root))
    parts = _parts_under(root_real, os.path.realpath(os.path.dirname(path)), path)
    name = os.path.basename(path)
    if not name or name in (os.curdir, os.pardir):
        raise ActorPathError(f"Path has no file name: {path!r}")
    return root_real, parts, name


def open_in_root(
    path: str | os.PathLike[str],
    flags: int = os.O_RDONLY,
    mode: int = 0o666,
    *,
    root: str | os.PathLike[str] | None = None,
    make_parents: bool = False,
) -> int:
    """`os.open` for a physical path that `resolve_virtual_path` returned, held inside the caller's
    mount (or `root`). Returns a descriptor the caller closes. `make_parents` creates missing folders
    on the way, as `os.makedirs` would."""
    path = os.path.abspath(path)
    root_real = os.path.realpath(_root_for(path, root))
    parts = _parts_under(root_real, os.path.realpath(path), path)
    if not parts:
        return os.open(root_real, flags | _O_CLOEXEC, mode)
    folder = _open_folder(root_real, parts[:-1], path, create=make_parents)
    try:
        return _open_no_follow(parts[-1], flags, mode, folder, path)
    finally:
        os.close(folder)


def read_bytes_in_root(path: str | os.PathLike[str], *, root: str | os.PathLike[str] | None = None) -> bytes:
    """The whole file at `path`, read through `open_in_root`."""
    with open(open_in_root(path, root=root), "rb") as f:
        return f.read()


def stat_in_root(
    path: str | os.PathLike[str],
    *,
    root: str | os.PathLike[str] | None = None,
    follow_symlinks: bool = True,
) -> os.stat_result:
    """`os.stat` (or `os.lstat`, with `follow_symlinks=False`) for a path held inside its mount."""
    if not follow_symlinks:
        path = os.path.abspath(path)
        root_abs = _root_for(path, root)
        if path in (root_abs, os.path.realpath(root_abs)):
            return os.stat(os.path.realpath(root_abs))
        root_real, parts, name = _parent_in_root(path, root)
        folder = _open_folder(root_real, parts, str(path))
        try:
            return os.stat(name, dir_fd=folder, follow_symlinks=False)
        finally:
            os.close(folder)
    fd = open_in_root(path, getattr(os, "O_PATH", os.O_RDONLY | os.O_NONBLOCK), root=root)
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def makedirs_in_root(path: str | os.PathLike[str], *, root: str | os.PathLike[str] | None = None) -> None:
    """`os.makedirs(path, exist_ok=True)` for a path held inside its mount."""
    path = os.path.abspath(path)
    root_real = os.path.realpath(_root_for(path, root))
    os.close(_open_folder(root_real, _parts_under(root_real, os.path.realpath(path), path), path, create=True))


def write_bytes_in_root(
    path: str | os.PathLike[str], data: bytes, *, root: str | os.PathLike[str] | None = None
) -> None:
    """Replace the file at `path` with `data`, all at once, as `app_kit.write_bytes` does, inside its
    mount. Missing folders are created; the file keeps its mode, and a new file is 0644."""
    root_real, parts, name = _parent_in_root(path, root)
    folder = _open_folder(root_real, parts, str(path), create=True)
    try:
        tmp = f".{name}.{secrets.token_hex(6)}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _O_CLOEXEC, 0o600, dir_fd=folder)
        try:
            with open(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
                try:
                    old = os.stat(name, dir_fd=folder, follow_symlinks=False)
                    keep = stat.S_IMODE(old.st_mode) if stat.S_ISREG(old.st_mode) else 0o644
                except FileNotFoundError:
                    keep = 0o644
                os.fchmod(f.fileno(), keep)
            os.replace(tmp, name, src_dir_fd=folder, dst_dir_fd=folder)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp, dir_fd=folder)
            raise
    finally:
        os.close(folder)


def unlink_in_root(path: str | os.PathLike[str], *, root: str | os.PathLike[str] | None = None) -> None:
    """`os.remove(path)` for a path held inside its mount."""
    root_real, parts, name = _parent_in_root(path, root)
    folder = _open_folder(root_real, parts, str(path))
    try:
        os.unlink(name, dir_fd=folder)
    finally:
        os.close(folder)


_TERM_CHARS = r"\s'\"),:;\]}!?>"
# Lookahead-only, so the separator is kept when a physical root becomes a virtual prefix: `<physical>/x` to `<prefix>/x`.
_SUFFIX_LA = r"(?=/|(?=$)|(?=[" + _TERM_CHARS + r"])|(?=\.(?:$|[" + _TERM_CHARS + r"])))"


def _redact_one(value: str, physical: str, prefix: str) -> str:
    if physical.rstrip("/") == prefix.rstrip("/"):
        return value  # identity mount (e.g. /filesystem → /filesystem): nothing to scrub
    phys_abs = str(Path(physical).absolute())
    out = value
    for root_value in dict.fromkeys((phys_abs.rstrip("/"), str(Path(phys_abs).resolve()).rstrip("/"))):
        if not root_value:
            continue
        out = re.sub(
            actor_paths._ROOT_PREFIX_RE + re.escape(root_value) + _SUFFIX_LA,
            prefix.rstrip("/") if prefix != "/" else "",
            out,
        )
    return out


def _canonical_prefix_by_physical(mounts: list[Mount]) -> dict[str, str]:
    """Each distinct physical root to its longest virtual prefix, so `/filesystem` is never rewritten to `/`."""
    by_phys: dict[str, str] = {}
    for m in mounts:
        phys = str(Path(m.physical).absolute()).rstrip("/")
        cur = by_phys.get(phys)
        if cur is None or len(m.prefix) > len(cur):
            by_phys[phys] = m.prefix
    return by_phys


def redact_physical_paths(
    value: str,
    *,
    root: str | os.PathLike[str] | None = None,
) -> str:
    """Scrub every mount's physical root from a tool-facing string, replacing each with its most
    specific virtual prefix. Longest physical first so nested roots don't leave fragments; identity
    roots (physical == prefix, e.g. ``/filesystem``) are skipped, leaving those paths intact."""
    mounts = _active_mounts(root)
    if mounts is None:
        return actor_paths.redact_physical_paths(value, root=root)
    out = value
    for phys, prefix in sorted(_canonical_prefix_by_physical(mounts).items(), key=lambda kv: len(kv[0]), reverse=True):
        out = _redact_one(out, phys, prefix)
    return out


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_physical_paths(value)
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def _redact_tool_result(result: Any) -> Any:
    from fastmcp.tools.tool import ToolResult  # type: ignore[reportMissingImports]

    if isinstance(result, str):
        return redact_physical_paths(result)
    if not isinstance(result, ToolResult):
        return result
    content = []
    for item in result.content:
        text = getattr(item, "text", None)
        if isinstance(text, str):
            content.append(item.model_copy(update={"text": redact_physical_paths(text)}))
        else:
            content.append(item)
    # ToolResult is not a pydantic model, so it is mutated in place.
    result.content = content
    result.structured_content = _redact_value(result.structured_content)
    result.meta = _redact_value(result.meta)
    return result


def _redact_exception(exc: Exception) -> Exception:
    exc.args = tuple(_redact_value(arg) for arg in exc.args)
    for attr in ("filename", "filename2", "strerror"):
        v = getattr(exc, attr, None)
        if isinstance(v, str):
            setattr(exc, attr, redact_physical_paths(v))
    notes = getattr(exc, "__notes__", None)
    if isinstance(notes, list):
        exc.__notes__ = [redact_physical_paths(n) if isinstance(n, str) else n for n in notes]
    exc.__cause__ = None
    exc.__context__ = None
    exc.__suppress_context__ = True
    return exc


class TenancyMiddleware(actor_paths.ActorMiddleware):
    """`ActorMiddleware` that redacts results and exceptions across all of the actor's mounts."""

    async def on_call_tool(self, context, call_next):  # type: ignore[override]
        actor_id = actor_paths.validate_actor_id(
            actor_paths.extract_bearer_actor_id(actor_paths._request_headers()) or actor_paths.TARGET_AGENT_ACTOR_ID
        )
        token = actor_paths._current_actor_id.set(actor_id)
        try:
            return _redact_tool_result(await call_next(context))
        except Exception as exc:  # noqa: BLE001 — re-raised, redacted
            raise _redact_exception(exc) from None
        finally:
            actor_paths._current_actor_id.reset(token)
