"""State directory outside the target repository, JSON I/O and time helpers.

`read_json`, `json_text`, `atomic_write` and `locked` are adapted from v1
agent_readiness/report.py and agent_readiness/cli.py (`read_json`,
`json_text`, `_atomic_write`, `_lock_directory`; project-authored, Apache-2.0).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, List, Optional
from uuid import uuid4

from . import gitio
from .errors import AgentReadyError


def utc_now() -> datetime:
    """Now in UTC, to the microsecond (r7 ruling 3)."""
    return datetime.now(timezone.utc)


def format_time(value: datetime) -> str:
    """UTC ISO 8601; fractional seconds are kept (6 digits) when there are any (r7 ruling 3)."""
    value = value.astimezone(timezone.utc)
    fraction = f".{value.microsecond:06d}" if value.microsecond else ""
    return value.strftime("%Y-%m-%dT%H:%M:%S") + fraction + "Z"


_DATETIME = re.compile(r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:[.,](\d+))?)?"
                       r"(Z|z|[+-]\d{2}(?::?\d{2})?)")
_DATE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def _zone(text: str) -> Optional[timezone]:
    if text in ("Z", "z"):
        return timezone.utc
    digits = text[1:].replace(":", "")
    hours, minutes = int(digits[:2]), int(digits[2:4] or 0)
    if hours > 23 or minutes > 59:
        return None
    offset = timedelta(hours=hours, minutes=minutes)
    return timezone(offset if text[0] == "+" else -offset)


def parse_time(value: object) -> Optional[datetime]:
    """The one time parser (r6 ruling 7), in UTC; None when it cannot be parsed.

    ISO 8601 date-times need a zone (`Z`, `+08:00`, `+0800`, `+08`) and may carry fractional seconds; a
    bare date means the end of that day, 23:59:59Z. A date-time without a zone is not guessed.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    try:
        match = _DATETIME.fullmatch(text)
        if match:
            year, month, day, hour, minute, second, fraction, zone = match.groups()
            tz = _zone(zone)
            if tz is None:
                return None
            micro = int((fraction or "0")[:6].ljust(6, "0"))
            return datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0), micro,
                            tzinfo=tz).astimezone(timezone.utc)
        match = _DATE.fullmatch(text)
        if match:
            year, month, day = match.groups()
            return datetime(int(year), int(month), int(day), 23, 59, 59, tzinfo=timezone.utc)
    except ValueError:
        return None
    return None


def find_times(value: str) -> List[datetime]:
    """Every zoned ISO 8601 date-time inside free text, parsed by `parse_time`."""
    found = []
    for match in _DATETIME.finditer(value or ""):
        parsed = parse_time(match.group(0))
        if parsed is not None:
            found.append(parsed)
    return found


def read_json(path: Path) -> dict:
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise AgentReadyError(f"{path}: duplicate JSON key {key!r}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise AgentReadyError(f"{path}: non-finite JSON number {value}")

    try:
        with Path(path).open(encoding="utf-8") as stream:
            data = json.load(stream, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)
    except json.JSONDecodeError as exc:
        raise AgentReadyError(f"{path}: invalid JSON ({exc.msg} at line {exc.lineno})") from exc
    if not isinstance(data, dict):
        raise AgentReadyError(f"{path}: expected a JSON object")
    return data


def json_text(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False, sort_keys=False) + "\n"


O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


def open_dir(path) -> int:
    """Open an existing directory; a symlink in the last component is refused (ELOOP/ENOTDIR)."""
    return os.open(str(path), os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW)


def _fd_path(descriptor: int) -> Optional[str]:
    """Real path of an open descriptor (macOS F_GETPATH, Linux /proc), None when unknown."""
    try:
        import fcntl
        if hasattr(fcntl, "F_GETPATH"):
            raw = fcntl.fcntl(descriptor, fcntl.F_GETPATH, b"\0" * 1024)
            return os.fsdecode(raw.split(b"\0", 1)[0])
    except (ImportError, OSError):
        pass
    proc = f"/proc/self/fd/{descriptor}"
    try:
        return os.readlink(proc)
    except OSError:
        return None


def _open_checked_dir(root: Path, directory: Path, inside_root: bool = False) -> int:
    """Open `directory` without following a final symlink and re-check where the descriptor really is.

    Outside-repository directories (state) must not resolve into any worktree or the shared git dir;
    `inside_root` directories (`.agent-ready`) must resolve to exactly `root/<name>`.
    """
    try:
        descriptor = open_dir(directory)
    except OSError as exc:
        raise AgentReadyError(f"写入目录不是普通目录（可能是符号链接）：{directory}（{exc.strerror}）") from exc
    try:
        real = _fd_path(descriptor) or os.path.realpath(directory)
        opened = os.fstat(descriptor)
        current = os.stat(real)
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise AgentReadyError(f"写入目录在核对时被替换了：{directory}")
        if inside_root:
            expected = Path(root).resolve() / Path(directory).name
            if Path(real).resolve() != expected:
                raise AgentReadyError(f"{directory} 解析后不在仓库里的原位置：{real}")
        else:
            ensure_outside(root, Path(real), "写入目录")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _existing_identity(directory: int, name: str):
    """(dev, ino) of an existing target relative to a checked directory, refusing links and aliases (P2-3)."""
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise AgentReadyError(f"写入目标不是普通文件：{name}")
    if info.st_nlink != 1:
        raise AgentReadyError(f"写入目标有别的硬链接（{info.st_nlink} 个名字），不写：{name}")
    return info.st_dev, info.st_ino


def _same_file(descriptor: int, before) -> None:
    opened = os.fstat(descriptor)
    if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
        raise AgentReadyError("打开的写入目标不是只有一个名字的普通文件")
    if before is not None and (opened.st_dev, opened.st_ino) != before:
        raise AgentReadyError("写入目标在核对和打开之间被换掉了")


def write_file(root: Path, path: Path, data: bytes, *, mode: str = "atomic", inside_root: bool = False) -> None:
    """Write through a checked parent descriptor; the file itself is never a followed symlink.

    mode: "atomic" (temp file + rename), "append", or "exclusive" (must not exist).
    """
    path = Path(path)
    directory = _open_checked_dir(root, path.parent, inside_root=inside_root)
    try:
        if mode == "append":
            flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | O_NOFOLLOW
            name = path.name
        elif mode == "exclusive":
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW
            name = path.name
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | O_NOFOLLOW
            name = f".{path.name}-{uuid4().hex}.tmp"
        before = _existing_identity(directory, name) if mode == "append" else None
        try:
            descriptor = os.open(name, flags, 0o600 if not inside_root else 0o644, dir_fd=directory)
        except OSError as exc:
            raise AgentReadyError(f"写不了 {path}（{exc.strerror}）") from exc
        try:
            _same_file(descriptor, before)
            with os.fdopen(descriptor, "wb", closefd=False) as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(descriptor)
        if mode == "atomic":
            try:
                os.replace(name, path.name, src_dir_fd=directory, dst_dir_fd=directory)
            except OSError as exc:
                try:
                    os.unlink(name, dir_fd=directory)
                except OSError:
                    pass
                raise AgentReadyError(f"写不了 {path}（{exc.strerror}）") from exc
            except BaseException:
                try:
                    os.unlink(name, dir_fd=directory)
                except OSError:
                    pass
                raise
    finally:
        os.close(directory)


def open_write(root: Path, path: Path):
    """A truncating binary stream for a log file, opened through a checked parent descriptor."""
    path = Path(path)
    directory = _open_checked_dir(root, path.parent)
    try:
        before = _existing_identity(directory, path.name)
        descriptor = os.open(path.name, os.O_WRONLY | os.O_CREAT | O_NOFOLLOW, 0o600, dir_fd=directory)
    except OSError as exc:
        raise AgentReadyError(f"写不了 {path}（{exc.strerror}）") from exc
    finally:
        os.close(directory)
    try:
        _same_file(descriptor, before)
        os.ftruncate(descriptor, 0)  # truncate only after the identity check
    except BaseException:
        os.close(descriptor)
        raise
    return os.fdopen(descriptor, "wb")


def atomic_write(root: Path, path: Path, content: str) -> None:
    write_file(root, path, content.encode("utf-8"), mode="atomic")


@contextlib.contextmanager
def locked(root: Path, directory: Path) -> Iterator[None]:
    """Exclusive advisory lock on a checked state directory (POSIX); no-op elsewhere."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        yield
        return
    descriptor = _open_checked_dir(root, directory)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def inside(root: Path, path: Path) -> bool:
    root = root.resolve()
    path = path.resolve()
    return path == root or root in path.parents


def repository_areas(root: Path) -> list:
    """Every worktree of the repository plus its shared Git directory."""
    areas = [Path(root).resolve(), gitio.common_dir(root)]
    for path in gitio.worktree_paths(root):
        if path not in areas:
            areas.append(path)
    return areas


def ensure_outside(root: Path, path: Path, what: str) -> Path:
    """Refuse a location inside any worktree of the repository or its shared Git directory."""
    resolved = Path(path).expanduser().resolve()
    for area in repository_areas(root):
        if inside(area, resolved):
            raise AgentReadyError(f"{what}必须在仓库外（落在 {area} 里）：{resolved}")
    return resolved


def state_base() -> Path:
    configured = os.environ.get("XDG_STATE_HOME")
    base = Path(configured).expanduser() if configured else Path.home() / ".local" / "state"
    return base / "agent-ready"


def repo_key(root: Path) -> str:
    """Stable per repository; every worktree maps to the same key via the common Git dir."""
    common = gitio.common_dir(root)
    name = common.parent.name if common.name == ".git" else common.name
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "repo"
    if name.endswith(".git"):
        name = name[:-4] or "repo"
    return f"{name}-{hashlib.sha256(str(common).encode('utf-8', 'surrogateescape')).hexdigest()[:16]}"


def repo_state_dir(root: Path, create: bool = True) -> Path:
    directory = ensure_outside(root, state_base() / repo_key(root), "状态目录")
    if create:
        directory.mkdir(parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
    return directory


def state_subdir(root: Path, name: str, create: bool = True) -> Path:
    """`<state>/<name>`: never a symlink, and its real path stays outside the repository (P0-1).

    Created and checked through the already-verified state directory descriptor (P2-3).
    """
    base = repo_state_dir(root, create=create)
    directory = base / name
    if not create:
        if directory.is_symlink():
            raise AgentReadyError(f"状态子目录不能是符号链接：{directory}")
        return directory
    parent = _open_checked_dir(root, base)
    try:
        try:
            os.mkdir(name, 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        try:
            child = os.open(name, os.O_RDONLY | O_DIRECTORY | O_NOFOLLOW, dir_fd=parent)
        except OSError as exc:
            raise AgentReadyError(f"状态子目录不是普通目录（可能是符号链接）：{directory}（{exc.strerror}）") from exc
        try:
            real = _fd_path(child) or os.path.realpath(directory)
            ensure_outside(root, Path(real), "状态子目录")
            os.fchmod(child, 0o700)
        finally:
            os.close(child)
    finally:
        os.close(parent)
    return directory


def new_id(prefix: str) -> str:
    return f"{prefix}{utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"
