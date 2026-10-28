"""Crash-safe JSON metadata persistence with cross-process locking."""

from __future__ import annotations

import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator


_PROCESS_LOCKS: dict[str, threading.RLock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()


def backup_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.bak")


@contextmanager
def metadata_lock(path: Path) -> Iterator[None]:
    """Serialize one metadata read/modify/write transaction across processes."""
    key = str(path.resolve())
    with _PROCESS_LOCKS_GUARD:
        process_lock = _PROCESS_LOCKS.setdefault(key, threading.RLock())
    with process_lock:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_name(f"{path.name}.lock")
        with lock_path.open("a+b") as lock_file:
            _lock_file(lock_file)
            try:
                # Initialize under the lock so concurrent first users cannot
                # both append a marker. Existing lock files are never shrunk.
                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write(b"0")
                    lock_file.flush()
                yield
            finally:
                _unlock_file(lock_file)


def read_json_with_recovery(
    path: Path,
    empty_payload: dict,
) -> tuple[dict, str | None]:
    """Read JSON, restoring a valid backup or quarantining corrupt metadata."""
    if not path.exists():
        return dict(empty_payload), None
    try:
        return _read_json(path), None
    except (OSError, json.JSONDecodeError, UnicodeError, ValueError) as primary_error:
        backup = backup_path(path)
        if backup.exists():
            try:
                payload = _read_json(backup)
                atomic_write_json(path, payload, preserve_backup=False)
                return payload, f"{path.name} 已损坏，已从 {backup.name} 恢复：{primary_error}"
            except (OSError, json.JSONDecodeError, UnicodeError, ValueError):
                pass

        quarantine = _quarantine_path(path)
        try:
            os.replace(path, quarantine)
            message = f"{path.name} 已损坏，已隔离为 {quarantine.name} 并使用空数据启动：{primary_error}"
        except OSError:
            message = f"{path.name} 无法读取且隔离失败，已使用空数据启动：{primary_error}"
        return dict(empty_payload), message


def atomic_write_json(path: Path, payload: dict, *, preserve_backup: bool = True) -> None:
    """Durably replace a JSON file and retain the previous valid generation."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    try:
        with temporary.open("wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        if preserve_backup and path.exists():
            current = _read_json(path)
            _write_backup(backup_path(path), current)
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("JSON 根节点必须是对象")
    return payload


def _write_backup(path: Path, payload: dict) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _quarantine_path(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    return path.with_name(f"{path.name}.corrupt-{stamp}")


def _fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _lock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


def _unlock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
