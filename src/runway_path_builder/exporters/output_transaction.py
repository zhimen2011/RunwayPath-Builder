"""Atomic grouped replacement for related export files."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Callable, Sequence


Writer = Callable[[Path], object]


class OutputWriteResult(list[Path]):
    """The committed paths, with non-fatal cleanup notices for the caller."""

    def __init__(self, paths=(), *, cleanup_warnings=()) -> None:
        super().__init__(paths)
        self.cleanup_warnings: tuple[str, ...] = tuple(cleanup_warnings)


class OutputRecoveryError(OSError):
    """A failed export whose recovery or cleanup needs attention."""

    def __init__(self, original_error: Exception, recovery_errors: Sequence[str]) -> None:
        self.original_error = original_error
        self.recovery_errors = tuple(recovery_errors)
        super().__init__(
            f"导出失败：{original_error}\n"
            "部分文件未自动恢复或清理，请保留以下文件并核对：\n"
            + "\n".join(self.recovery_errors)
        )


def write_output_group(
    outputs: Sequence[tuple[Path, Writer]], *, cancel_check=None,
) -> OutputWriteResult:
    """Stage all outputs, then replace the complete set with rollback on failure."""
    if not outputs:
        return OutputWriteResult()
    outputs = [(Path(target), writer) for target, writer in outputs]
    target_keys = [os.path.normcase(str(target.resolve())) for target, _writer in outputs]
    if len(target_keys) != len(set(target_keys)):
        raise ValueError("同一导出任务不能包含重复的目标文件")
    token = uuid.uuid4().hex
    staged: list[tuple[Path, Path]] = []
    backups: list[tuple[Path, Path]] = []
    committed: list[Path] = []
    try:
        for target, writer in outputs:
            _check_cancel(cancel_check)
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.stem}.{token}.part{target.suffix}")
            # A writer may create a partial file before raising.
            staged.append((target, temporary))
            writer(temporary)
            if not temporary.is_file():
                raise OSError(f"导出器未生成临时文件: {temporary}")
            _check_cancel(cancel_check)

        for target, _temporary in staged:
            _check_cancel(cancel_check)
            if target.exists():
                backup = target.with_name(f".{target.name}.{token}.rollback")
                backups.append((target, backup))
                os.replace(target, backup)
        for target, temporary in staged:
            _check_cancel(cancel_check)
            # Register before replace: an error after the filesystem operation
            # must still allow recovery of the affected target.
            committed.append(target)
            os.replace(temporary, target)
    except Exception as original_error:
        recovery_errors: list[str] = []
        backed_up_targets = {target for target, _backup in backups}
        for target in reversed(committed):
            if target not in backed_up_targets:
                notice = _try_unlink(target)
                if notice:
                    recovery_errors.append(f"未删除本次生成的文件：{notice}")
        for target, backup in reversed(backups):
            if backup.exists():
                try:
                    # Do not unlink the new target first. If restore fails,
                    # both the new target and the old backup remain available.
                    os.replace(backup, target)
                except OSError as exc:
                    recovery_errors.append(
                        f"目标 {target.resolve()}；旧文件备份 {backup.resolve()}；恢复失败：{exc}"
                    )
            elif target in committed or not target.exists():
                recovery_errors.append(
                    f"目标 {target.resolve()}；预期旧文件备份 {backup.resolve()} 不存在，无法确认恢复"
                )
        for _target, temporary in staged:
            notice = _try_unlink(temporary)
            if notice:
                recovery_errors.append(f"临时文件未清理：{notice}")
        if recovery_errors:
            raise OutputRecoveryError(original_error, recovery_errors) from original_error
        raise
    # Old backups are disposable only after the entire group has committed.
    warnings = []
    for path in [*(backup for _target, backup in backups), *(part for _target, part in staged)]:
        notice = _try_unlink(path)
        if notice:
            warnings.append(f"导出已完成，但备份或临时文件未清理：{notice}")
    return OutputWriteResult((target for target, _writer in outputs), cleanup_warnings=warnings)


def _try_unlink(path: Path) -> str | None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        return f"{path.resolve()}（{exc}）"
    return None


def _check_cancel(cancel_check) -> None:
    if cancel_check is not None and cancel_check():
        raise InterruptedError("导出已取消，未保留本次不完整输出")
