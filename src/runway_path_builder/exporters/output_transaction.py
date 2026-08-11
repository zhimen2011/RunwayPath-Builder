"""Atomic grouped replacement for related export files."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Callable, Sequence


Writer = Callable[[Path], object]


def write_output_group(outputs: Sequence[tuple[Path, Writer]]) -> list[Path]:
    """Stage all outputs, then replace the complete set with rollback on failure."""
    if not outputs:
        return []
    token = uuid.uuid4().hex
    staged: list[tuple[Path, Path]] = []
    backups: list[tuple[Path, Path]] = []
    committed: list[Path] = []
    try:
        for target, writer in outputs:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.stem}.{token}.part{target.suffix}")
            writer(temporary)
            if not temporary.exists():
                raise OSError(f"导出器未生成临时文件: {temporary}")
            staged.append((target, temporary))

        for target, _temporary in staged:
            if target.exists():
                backup = target.with_name(f".{target.name}.{token}.rollback")
                os.replace(target, backup)
                backups.append((target, backup))
        for target, temporary in staged:
            os.replace(temporary, target)
            committed.append(target)
        for _target, backup in backups:
            _safe_unlink(backup)
        return [target for target, _writer in outputs]
    except Exception:
        for target in reversed(committed):
            _safe_unlink(target)
        for target, backup in reversed(backups):
            if backup.exists():
                os.replace(backup, target)
        raise
    finally:
        for _target, temporary in staged:
            _safe_unlink(temporary)
        for _target, backup in backups:
            _safe_unlink(backup)


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
