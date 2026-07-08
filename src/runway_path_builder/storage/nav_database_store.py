"""Persistent local storage for imported navigation databases."""

from __future__ import annotations

import filecmp
import json
import os
import shutil
import sys
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path

from runway_path_builder.parsers.nav_database import create_nav_parser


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
        use_default_root = root_dir is None and not os.environ.get(STORE_ENV_VAR)
        self.root_dir = Path(root_dir) if root_dir is not None else default_data_dir()
        self.database_dir = self.root_dir / "nav_databases"
        self.metadata_path = self.root_dir / "nav_databases.json"
        if use_default_root:
            self._migrate_legacy_store_if_needed()

    def list_databases(self) -> list[ImportedNavDatabase]:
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
    ) -> ImportedNavDatabase:
        source = Path(source_path).expanduser().resolve()
        airport_count = _validate_nav_database(source)

        existing = self._find_existing_database(source)
        if existing is not None:
            return self.set_active(existing.database_id)

        self.database_dir.mkdir(parents=True, exist_ok=True)
        database_id = uuid.uuid4().hex
        suffix = source.suffix.lower()
        target = self.database_dir / f"{source.stem}_{database_id[:8]}{suffix}"
        shutil.copy2(source, target)

        imported = ImportedNavDatabase(
            database_id=database_id,
            display_name=display_name or source.name,
            internal_path=str(target),
            original_path=str(source),
            imported_at=datetime.now(timezone.utc).isoformat(),
            file_type=suffix.lstrip("."),
            airport_count=airport_count,
            active=True,
        )
        databases = [database for database in self.list_databases() if database.database_id != database_id]
        databases = [
            ImportedNavDatabase(**{**asdict(database), "active": False})
            for database in databases
        ]
        databases.append(imported)
        self._write_metadata(databases)
        return imported

    def delete_database(self, database_id: str) -> ImportedNavDatabase:
        """Remove one imported database record and its internal copy."""
        databases = self.list_databases()
        selected: ImportedNavDatabase | None = None
        remaining: list[ImportedNavDatabase] = []
        for database in databases:
            if database.database_id == database_id:
                selected = database
            else:
                remaining.append(database)
        if selected is None:
            raise LookupError(f"未找到导航数据库记录: {database_id}")

        if selected.path.exists() and selected.path.is_file() and self._is_internal_database_path(selected.path):
            selected.path.unlink()

        if remaining and not any(database.active for database in remaining):
            remaining = [
                replace(database, active=index == 0)
                for index, database in enumerate(remaining)
            ]
        self._write_metadata(remaining)
        return selected

    def set_active(self, database_id: str) -> ImportedNavDatabase:
        databases = self.list_databases()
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

    def _find_existing_database(self, source: Path) -> ImportedNavDatabase | None:
        suffix = source.suffix.lower().lstrip(".")
        for database in self.list_databases():
            if database.file_type.lower() != suffix:
                continue
            if not database.path.exists():
                continue
            if _same_path(database.original_path, source):
                return database
            if _same_path(database.internal_path, source):
                return database
            if _same_file_content(source, database.path):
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

    def _migrate_legacy_store_if_needed(self) -> None:
        """Copy the old AppData store into the local application data folder once."""
        if self.metadata_path.exists():
            return

        legacy_root = legacy_data_dir()
        try:
            if legacy_root.resolve() == self.root_dir.resolve():
                return
        except OSError:
            return

        legacy_metadata_path = legacy_root / "nav_databases.json"
        if not legacy_metadata_path.exists():
            return

        try:
            payload = json.loads(legacy_metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return

        migrated_databases: list[ImportedNavDatabase] = []
        for item in payload.get("databases", []):
            if not isinstance(item, dict):
                continue
            source = Path(str(item.get("internal_path", "")))
            if not source.exists() or not source.is_file():
                continue

            self.database_dir.mkdir(parents=True, exist_ok=True)
            target = self._available_database_target(source.name)
            try:
                shutil.copy2(source, target)
            except OSError:
                continue

            migrated_item = {**item, "internal_path": str(target)}
            try:
                migrated_databases.append(ImportedNavDatabase(**migrated_item))
            except TypeError:
                target.unlink(missing_ok=True)

        if migrated_databases:
            self._write_metadata(migrated_databases)

    def _available_database_target(self, file_name: str) -> Path:
        target = self.database_dir / file_name
        if not target.exists():
            return target
        source_name = Path(file_name)
        return self.database_dir / f"{source_name.stem}_{uuid.uuid4().hex[:8]}{source_name.suffix}"

    def _read_metadata(self) -> dict:
        if not self.metadata_path.exists():
            return {"databases": []}
        with self.metadata_path.open("r", encoding="utf-8") as file:
            return json.load(file)

    def _write_metadata(self, databases: list[ImportedNavDatabase]) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        payload = {"databases": [asdict(database) for database in databases]}
        self.metadata_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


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


def _same_file_content(left: Path, right: Path) -> bool:
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        return filecmp.cmp(left, right, shallow=False)
    except OSError:
        return False
