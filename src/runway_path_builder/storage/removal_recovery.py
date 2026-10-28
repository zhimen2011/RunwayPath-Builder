"""Recovery records for removing registrations without deleting their files."""

from __future__ import annotations

import hashlib
import json
import stat
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


def save_removal_manifest(
    backup_dir: Path,
    *,
    record_key: str,
    record: dict,
    internal_path: Path,
    metadata_before: dict,
    writer: Callable,
) -> tuple[Path, bool]:
    """Persist the complete previous registration before changing any pointers."""
    file_state = _file_state(internal_path)
    now = datetime.now(timezone.utc)
    manifest_path = backup_dir / f"{now.strftime('%Y%m%dT%H%M%S%fZ')}-remove-{uuid.uuid4().hex}.json"
    writer(
        manifest_path,
        {
            "operation": "remove_registration",
            "created_at": now.isoformat(),
            "note": (
                "仅取消登记，不删除或移动内部文件；可用文件保留原路径。"
                "文件原已缺失或不是普通文件时，此清单不能恢复该文件。"
            ),
            "records": [{record_key: record, **file_state}],
            "metadata_before": metadata_before,
        },
        preserve_backup=False,
    )
    return manifest_path, file_state["file_available"]


def commit_removal(
    *,
    metadata_path: Path,
    metadata_before: dict,
    recovery_path: Path,
    internal_path: Path,
    label: str,
    commit: Callable[[], None],
    writer: Callable,
) -> None:
    """Restore old registration after failures, including errors after rename."""
    try:
        commit()
    except Exception as original_error:
        try:
            current = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current = None
        if current != metadata_before:
            try:
                writer(metadata_path, metadata_before, preserve_backup=False)
            except Exception as restore_error:
                raise OSError(
                    f"{label}移除登记失败：{original_error}；原登记自动恢复失败：{restore_error}。\n"
                    f"本次操作未删除或移动任何数据文件。请核对登记文件：{metadata_path.resolve()}\n"
                    f"内部文件原路径：{internal_path.resolve()}\n"
                    f"恢复清单：{recovery_path.resolve()}"
                ) from original_error
        raise OSError(
            f"{label}移除登记失败，原登记已保留或恢复：{original_error}。\n"
            f"本次操作未删除或移动任何数据文件。恢复清单：{recovery_path.resolve()}"
        ) from original_error


def removal_message(label: str, recovery_path: Path, internal_path: Path, available: bool) -> str:
    if available:
        detail = f"内部文件保留在原路径，可用于恢复：{internal_path.resolve()}"
    else:
        detail = (
            f"内部文件原已缺失或不是普通文件，清单仅保留登记信息，不能恢复该文件："
            f"{internal_path.resolve()}"
        )
    return f"{label}已从列表移除；{detail}。\n恢复清单：{recovery_path.resolve()}"


def _file_state(path: Path) -> dict:
    try:
        info = path.stat()
    except FileNotFoundError:
        return {
            "file_available": False, "file_status": "missing",
            "size_bytes": None, "sha256": None,
        }
    if not stat.S_ISREG(info.st_mode):
        return {
            "file_available": False, "file_status": "not_regular_file",
            "size_bytes": info.st_size, "sha256": None,
        }
    digest = hashlib.sha256()
    with path.open("rb") as reader:
        while chunk := reader.read(1024 * 1024):
            digest.update(chunk)
    return {
        "file_available": True, "file_status": "available",
        "size_bytes": info.st_size, "sha256": digest.hexdigest(),
    }
