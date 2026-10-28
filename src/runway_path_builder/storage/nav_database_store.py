"""Persistent local storage for imported navigation databases."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from runway_path_builder.parsers.nav_database import create_nav_parser
from runway_path_builder.parsers.nav_diagnostics import file_signature
from runway_path_builder.storage.atomic_json import (
    atomic_write_json,
    metadata_lock,
    read_json_with_recovery,
)
from runway_path_builder.storage.removal_recovery import (
    commit_removal,
    removal_message,
    save_removal_manifest,
)


STORE_ENV_VAR = "RUNWAY_PATH_BUILDER_DATA_DIR"
LOCAL_DATA_DIR_NAME = "database"
LEGACY_APP_DATA_DIR_NAME = "RunwayPathBuilder"


@dataclass(frozen=True)
class ImportedNavDatabase:
    """One navigation database copied into the application's data directory."""

    database_id: str
    display_name: str
    internal_path: str
    original_path: str
    imported_at: str
    file_type: str
    airport_count: int
    active: bool = False

    @property
    def path(self) -> Path:
        return Path(self.internal_path)


class NavDatabaseStore:
    """Import, remember and load local copies of navigation databases."""

    def __init__(self, root_dir: str | Path | None = None) -> None:
        self.root_dir = Path(root_dir) if root_dir is not None else default_data_dir()
        self.database_dir = self.root_dir / "nav_databases"
        self.metadata_path = self.root_dir / "nav_databases.json"
        self.backup_dir = self.root_dir / "nav_database_backups"
        self._recovery_notices: list[str] = []
        self.last_import_message = ""
        self.last_delete_message = ""

    def list_databases(self) -> list[ImportedNavDatabase]:
        with metadata_lock(self.metadata_path):
            return self._list_databases_unlocked()

    def _list_databases_unlocked(self) -> list[ImportedNavDatabase]:
        payload = self._read_metadata()
        databases: list[ImportedNavDatabase] = []
        changed = False
        for item in payload.get("databases", []):
            try:
                database = ImportedNavDatabase(**item)
            except TypeError:
                changed = True
                continue
            repaired = self._repair_database_path(database)
            if repaired != database:
                changed = True
            databases.append(repaired)
        if changed:
            self._write_metadata(databases)
        return databases

    def active_database(self) -> ImportedNavDatabase | None:
        for database in self.list_databases():
            if database.active and database.path.exists():
                return database
        return None

    def import_database(
        self,
        source_path: str | Path,
        display_name: str | None = None,
        *,
        progress_callback=None,
        cancel_check=None,
    ) -> ImportedNavDatabase:
        source = Path(source_path).expanduser().resolve()
        self.last_import_message = ""
        _check_cancel(cancel_check)
        source_signature = _file_signature(source)
        _assert_sqlite_source_ready(source)
        self.database_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        suffix = source.suffix.lower()
        target = self.database_dir / f"{source.stem}_{token}{suffix}"
        # Keep the extension: parsers choose their format from the suffix.
        part = target.with_name(f".{target.stem}.part{suffix}")
        target_created = False
        committed = False
        try:
            _report_progress(progress_callback, 5, "复制并验证导航数据库")
            _copy_file_with_progress(
                source, part, progress_callback=progress_callback, cancel_check=cancel_check,
            )
            _check_cancel(cancel_check)
            _assert_sqlite_source_ready(source)
            airport_count = _validate_nav_database(part)
            digest = _file_sha256(part, cancel_check=cancel_check)
            with metadata_lock(self.metadata_path):
                previous = self._list_databases_unlocked()
                same_source = [
                    database for database in previous
                    if _same_path(database.original_path, source)
                ]
                # Prefer the active record in older stores containing duplicate
                # source paths. Unrelated libraries must never be overwritten.
                existing = max(
                    same_source, key=lambda item: (item.active, item.imported_at, item.database_id),
                    default=None,
                )
                if existing is None:
                    existing = self._find_existing_database(
                        part, databases=previous, source_digest=digest,
                        cancel_check=cancel_check,
                    )
                identical = (
                    existing is not None
                    and _same_file_content(
                        part, existing.path, left_digest=digest, cancel_check=cancel_check,
                    )
                )
                _assert_source_unchanged(
                    source, source_signature, digest, cancel_check=cancel_check,
                )
                if identical:
                    assert existing is not None
                    imported = replace(existing, active=True)
                    archived = [
                        database for database in same_source
                        if database.database_id != existing.database_id
                    ]
                else:
                    imported = ImportedNavDatabase(
                        database_id=existing.database_id if same_source and existing else uuid.uuid4().hex,
                        display_name=display_name or (
                            existing.display_name if same_source and existing else source.name
                        ),
                        internal_path=str(target),
                        original_path=str(source),
                        imported_at=datetime.now(timezone.utc).isoformat(),
                        file_type=suffix.lstrip("."),
                        airport_count=airport_count,
                        active=True,
                    )
                    archived = same_source

                recovery_path = None
                if archived:
                    recovery_path = self._save_import_backup(
                        source, archived, previous, cancel_check=cancel_check,
                    )
                removed_ids = {database.database_id for database in archived}
                updated = [
                    replace(database, active=False)
                    for database in previous
                    if database.database_id != imported.database_id
                    and database.database_id not in removed_ids
                ]
                updated.append(imported)
                _check_cancel(cancel_check)
                if not identical:
                    os.replace(part, target)
                    target_created = True
                _report_progress(progress_callback, 95, "提交导航库元数据")
                _check_cancel(cancel_check)
                # A long backup/comparison must not conceal source changes.
                _assert_source_unchanged(
                    source, source_signature, digest, cancel_check=cancel_check,
                )
                self._commit_import_metadata(updated, previous, recovery_path)
                committed = True
                if identical:
                    message = "内容一致，已激活现有导航数据库"
                elif same_source:
                    message = "同一来源导航库内容已更新，已保留原登记编号并启用新数据"
                else:
                    message = "导航数据库导入完成"
                if recovery_path is not None:
                    message += f"；旧版恢复清单：{recovery_path.resolve()}"
                self.last_import_message = message
            # A UI notification failure after commit must not remove valid data.
            try:
                _report_progress(progress_callback, 100, self.last_import_message)
            except Exception as exc:
                self._recovery_notices.append(f"导航库已成功提交，但完成通知失败：{exc}")
            return imported
        except Exception:
            if target_created and not committed and self._candidate_is_unreferenced(target):
                _remove_import_temporary(target, self._recovery_notices)
            raise
        finally:
            _remove_import_temporary(part, self._recovery_notices)

    def _save_import_backup(
        self, source: Path, archived: list[ImportedNavDatabase],
        previous: list[ImportedNavDatabase], *, cancel_check=None,
    ) -> Path:
        """Keep durable recovery records independent of the rolling JSON .bak."""
        records = []
        for database in archived:
            _check_cancel(cancel_check)
            available = database.path.is_file()
            records.append({
                "database": asdict(database),
                "file_available": available,
                "sha256": _file_sha256(database.path, cancel_check=cancel_check) if available else None,
            })
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path = self.backup_dir / f"{stamp}-{uuid.uuid4().hex}.json"
        atomic_write_json(path, {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_path": str(source),
            "note": "原内部文件保留在原路径，仅供恢复，不参与自动检索。",
            "records": records,
            "metadata_before": {"databases": [asdict(database) for database in previous]},
        }, preserve_backup=False)
        return path

    def _commit_import_metadata(
        self, updated: list[ImportedNavDatabase], previous: list[ImportedNavDatabase],
        recovery_path: Path | None,
    ) -> None:
        previous_payload = {"databases": [asdict(database) for database in previous]}
        try:
            self._write_metadata(updated)
        except Exception as original_error:
            # A filesystem error may have been raised after the atomic rename.
            # Restore the known old pointer before considering a candidate disposable.
            try:
                current = json.loads(self.metadata_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                current = None
            if current != previous_payload and not (current is None and not previous and not self.metadata_path.exists()):
                try:
                    atomic_write_json(self.metadata_path, previous_payload, preserve_backup=False)
                except Exception as restore_error:
                    raise OSError(
                        f"导航库元数据提交失败：{original_error}；旧登记自动恢复失败：{restore_error}。\n"
                        f"新旧内部文件已保留，请核对 {self.metadata_path.resolve()}。\n"
                        f"旧版恢复清单：{recovery_path.resolve() if recovery_path else '无旧登记；请保留当前内部文件'}"
                    ) from original_error
            raise

    def _candidate_is_unreferenced(self, target: Path) -> bool:
        """Only discard a candidate when both recoverable metadata generations agree."""
        for path in (
            self.metadata_path, self.metadata_path.with_name(f"{self.metadata_path.name}.bak"),
        ):
            if not path.exists():
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                records = payload["databases"]
                if not isinstance(records, list):
                    return False
                if any(_same_path(record["internal_path"], target) for record in records):
                    return False
            except (OSError, ValueError, KeyError, TypeError):
                return False
        return True

    def delete_database(self, database_id: str) -> ImportedNavDatabase:
        """Remove a registration, keeping the internal copy available for recovery."""
        self.last_delete_message = ""
        with metadata_lock(self.metadata_path):
            return self._delete_database_unlocked(database_id)

    def _delete_database_unlocked(self, database_id: str) -> ImportedNavDatabase:
        databases = self._list_databases_unlocked()
        selected: ImportedNavDatabase | None = None
        remaining: list[ImportedNavDatabase] = []
        for database in databases:
            if database.database_id == database_id:
                selected = database
            else:
                remaining.append(database)
        if selected is None:
            raise LookupError(f"未找到导航数据库记录: {database_id}")

        metadata_before = self._read_metadata()
        recovery_path, available = save_removal_manifest(
            self.backup_dir,
            record_key="database",
            record=asdict(selected),
            internal_path=selected.path,
            metadata_before=metadata_before,
            writer=atomic_write_json,
        )
        # Removing an unrelated backup is not permission to change a missing
        # primary library. Keep its active registration so the UI can report it.
        if selected.active or not any(database.active for database in databases):
            next_active = next(
                (database for database in remaining if database.active and database.path.is_file()),
                None,
            )
            if next_active is None:
                next_active = next((database for database in remaining if database.path.is_file()), None)
            remaining = [
                replace(database, active=next_active is not None and database.database_id == next_active.database_id)
                for database in remaining
            ]
        commit_removal(
            metadata_path=self.metadata_path,
            metadata_before=metadata_before,
            recovery_path=recovery_path,
            internal_path=selected.path,
            label="导航数据库",
            commit=lambda: self._write_metadata(remaining),
            writer=atomic_write_json,
        )
        self.last_delete_message = removal_message("导航数据库", recovery_path, selected.path, available)
        return selected

    def set_active(self, database_id: str) -> ImportedNavDatabase:
        with metadata_lock(self.metadata_path):
            return self._set_active_unlocked(database_id)

    def _set_active_unlocked(self, database_id: str) -> ImportedNavDatabase:
        databases = self._list_databases_unlocked()
        selected: ImportedNavDatabase | None = None
        updated: list[ImportedNavDatabase] = []
        for database in databases:
            active = database.database_id == database_id
            record = ImportedNavDatabase(**{**asdict(database), "active": active})
            updated.append(record)
            if active:
                selected = record
        if selected is None:
            raise LookupError(f"未找到导航数据库记录: {database_id}")
        if not selected.path.exists():
            raise FileNotFoundError(f"内部导航数据库文件不存在: {selected.path}")
        self._write_metadata(updated)
        return selected

    def _find_existing_database(
        self, source: Path, *, databases: list[ImportedNavDatabase] | None = None,
        source_digest: str | None = None, cancel_check=None,
    ) -> ImportedNavDatabase | None:
        suffix = source.suffix.lower().lstrip(".")
        for database in databases if databases is not None else self._list_databases_unlocked():
            _check_cancel(cancel_check)
            if database.file_type.lower() != suffix:
                continue
            if not database.path.exists():
                continue
            if _same_file_content(
                source, database.path, left_digest=source_digest, cancel_check=cancel_check,
            ):
                return database
        return None

    def _repair_database_path(self, database: ImportedNavDatabase) -> ImportedNavDatabase:
        if database.path.exists():
            return database
        candidate = self.database_dir / database.path.name
        if candidate.exists() and candidate.is_file():
            return replace(database, internal_path=str(candidate))
        return database

    def _is_internal_database_path(self, path: Path) -> bool:
        try:
            resolved_path = path.resolve()
            resolved_dir = self.database_dir.resolve()
        except OSError:
            return False
        return resolved_path == resolved_dir or resolved_dir in resolved_path.parents

    def _read_metadata(self) -> dict:
        payload, notice = read_json_with_recovery(self.metadata_path, {"databases": []})
        if notice and notice not in self._recovery_notices:
            self._recovery_notices.append(notice)
        return payload

    def _write_metadata(self, databases: list[ImportedNavDatabase]) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        payload = {"databases": [asdict(database) for database in databases]}
        atomic_write_json(self.metadata_path, payload)

    def pop_recovery_notices(self) -> list[str]:
        """Return and clear metadata recovery notifications for the UI."""
        notices = list(self._recovery_notices)
        self._recovery_notices.clear()
        return notices


def default_data_dir() -> Path:
    """Return the local application data directory used outside tests."""
    override = os.environ.get(STORE_ENV_VAR)
    if override:
        return Path(override)
    return application_root_dir() / LOCAL_DATA_DIR_NAME


def application_root_dir() -> Path:
    """Return the source project root or the frozen executable directory."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent

    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "run_gui.py").exists() and (parent / "src").is_dir():
            return parent
    return current.parents[3]


def legacy_data_dir() -> Path:
    """Return the data directory used by older AppData-based versions."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / LEGACY_APP_DATA_DIR_NAME
    return Path.home() / ".runway_path_builder"


def _validate_nav_database(path: Path) -> int:
    with create_nav_parser(path) as parser:
        airport_icaos = parser.list_airport_icaos()
    if not airport_icaos:
        raise ValueError("导航数据库中未读取到机场")
    return len(airport_icaos)


def _same_path(left: str | Path, right: str | Path) -> bool:
    try:
        return Path(left).expanduser().resolve() == Path(right).expanduser().resolve()
    except OSError:
        return str(left) == str(right)


def _same_file_content(
    left: Path, right: Path, *, left_digest: str | None = None, cancel_check=None,
) -> bool:
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        return (left_digest or _file_sha256(left, cancel_check=cancel_check)) == _file_sha256(
            right, cancel_check=cancel_check,
        )
    except InterruptedError:
        raise
    except OSError:
        return False


def _file_signature(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _file_sha256(path: Path, *, cancel_check=None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as reader:
        while True:
            _check_cancel(cancel_check)
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _assert_source_unchanged(
    source: Path, signature: tuple[int, int, int, int], digest: str, *, cancel_check=None,
) -> None:
    _assert_sqlite_source_ready(source)
    if (
        _file_signature(source) != signature
        or _file_sha256(source, cancel_check=cancel_check) != digest
        or _file_signature(source) != signature
    ):
        raise OSError("导航数据库源文件在导入期间发生变化，未更新登记数据；请停止修改后重新导入")
    _assert_sqlite_source_ready(source)


def _assert_sqlite_source_ready(source: Path) -> None:
    """Raw copying is safe only when no source pages remain in sidecar logs."""
    if source.suffix.lower() not in {".sqlite", ".db"}:
        return
    wal_has_pages = file_signature(source)[1] is not None
    journal = Path(str(source) + "-journal")
    try:
        journal_has_data = journal.stat().st_size > 0
    except FileNotFoundError:
        journal_has_data = False
    if wal_has_pages or journal_has_data:
        raise OSError(
            f"SQLite 导航数据库存在尚未合并或正在使用的日志：{source.name}。"
            "请关闭正在写入该数据库的程序，待日志正常合并后重新导入；"
            "不要手动删除日志文件。原登记未更新。"
        )


def _remove_import_temporary(path: Path, notices: list[str]) -> None:
    # Only called for our private staging file or an unreferenced candidate.
    # Read-only validation of a WAL-mode copy may leave empty WAL/SHM files.
    for temporary in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        try:
            temporary.unlink(missing_ok=True)
        except OSError as exc:
            notices.append(f"导航库临时文件未清理，请核对 {temporary.resolve()}：{exc}")


def _copy_file_with_progress(source: Path, target: Path, *, progress_callback, cancel_check) -> None:
    total = max(1, source.stat().st_size)
    copied = 0
    with source.open("rb") as reader, target.open("wb") as writer:
        while True:
            _check_cancel(cancel_check)
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            writer.write(chunk)
            copied += len(chunk)
            _report_progress(progress_callback, 10 + int(80 * copied / total), "复制导航数据库")
        writer.flush()
        os.fsync(writer.fileno())
    shutil.copystat(source, target)


def _check_cancel(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise InterruptedError("操作已取消")


def _report_progress(callback, value: int, text: str) -> None:
    if callback is not None:
        callback(max(0, min(100, int(value))), text)
