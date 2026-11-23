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
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional
from uuid import uuid4

from . import gitio
from .errors import AgentReadyError


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def format_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_ISO = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})")


def parse_time(value: object) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp that carries a timezone; None when invalid."""
    if not isinstance(value, str) or not _ISO.fullmatch(value.strip()):
        return None
    raw = value.strip().replace(" ", "T")
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    elif re.search(r"[+-]\d{4}$", raw):
        raw = raw[:-2] + ":" + raw[-2:]
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


def find_time(value: str) -> Optional[datetime]:
    """First timezone-qualified ISO-8601 timestamp inside free text."""
    match = _ISO.search(value or "")
    return parse_time(match.group(0)) if match else None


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


def atomic_write(path: Path, content: str) -> None:
    temporary = path.with_name(f".{path.name}-{uuid4().hex}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        if temporary.exists():
            temporary.unlink()
        raise


@contextlib.contextmanager
def locked(directory: Path) -> Iterator[None]:
    """Exclusive advisory lock on a directory (POSIX); no-op elsewhere."""
    try:
        import fcntl
    except ImportError:  # pragma: no cover - non-POSIX
        yield
        return
    descriptor = os.open(directory, os.O_RDONLY)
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


def new_id(prefix: str) -> str:
    return f"{prefix}{utc_now().strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}"
