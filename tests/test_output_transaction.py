import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from runway_path_builder.exporters.output_transaction import (
    OutputRecoveryError,
    OutputWriteResult,
    write_output_group,
)


class OutputTransactionTest(unittest.TestCase):
    def test_partial_writer_file_is_cleaned_without_touching_old_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "result.xlsx"
            target.write_text("old", encoding="utf-8")

            def partial_writer(path):
                path.write_text("partial", encoding="utf-8")
                raise OSError("writer failed")

            with self.assertRaisesRegex(OSError, "writer failed"):
                write_output_group([(target, partial_writer)])
            self.assertEqual(target.read_text(encoding="utf-8"), "old")
            self.assertEqual(list(root.iterdir()), [target])

    def test_recovery_failure_preserves_backup_and_continues_restoring_other_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            real_replace = os.replace

            def fail_commit_and_one_restore(source, target):
                source, target = Path(source), Path(target)
                if target == second and (".part" in source.name or source.suffix == ".rollback"):
                    raise PermissionError("second file locked")
                return real_replace(source, target)

            with (
                patch(
                    "runway_path_builder.exporters.output_transaction.os.replace",
                    side_effect=fail_commit_and_one_restore,
                ),
                self.assertRaises(OutputRecoveryError) as caught,
            ):
                write_output_group(self._new_pair(first, second))

            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            backup = next(root.glob("*.rollback"))
            self.assertEqual(backup.read_text(encoding="utf-8"), "old-kml")
            self.assertIn(str(backup.resolve()), str(caught.exception))
            self.assertIn(str(second.resolve()), str(caught.exception))
            self.assertFalse(list(root.glob("*.part.*")))

    def test_all_failed_restores_keep_every_old_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            real_replace = os.replace

            def fail_commit_and_restores(source, target):
                source, target = Path(source), Path(target)
                if (target == second and ".part" in source.name) or source.suffix == ".rollback":
                    raise OSError("filesystem blocked")
                return real_replace(source, target)

            with (
                patch(
                    "runway_path_builder.exporters.output_transaction.os.replace",
                    side_effect=fail_commit_and_restores,
                ),
                self.assertRaises(OutputRecoveryError) as caught,
            ):
                write_output_group(self._new_pair(first, second))

            backups = list(root.glob("*.rollback"))
            self.assertEqual(
                {backup.read_text(encoding="utf-8") for backup in backups},
                {"old-xlsx", "old-kml"},
            )
            self.assertEqual(len(caught.exception.recovery_errors), 2)
            # Restore never pre-deletes a successfully committed new target.
            self.assertEqual(first.read_text(encoding="utf-8"), "new-xlsx")

    def test_backup_stage_failure_restores_already_backed_up_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            real_replace = os.replace

            def fail_second_backup(source, target):
                if Path(source) == second and Path(target).suffix == ".rollback":
                    raise OSError("cannot back up second file")
                return real_replace(source, target)

            with (
                patch(
                    "runway_path_builder.exporters.output_transaction.os.replace",
                    side_effect=fail_second_backup,
                ),
                self.assertRaisesRegex(OSError, "cannot back up"),
            ):
                write_output_group(self._new_pair(first, second))
            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")
            self.assertEqual(set(root.iterdir()), {first, second})

    def test_failed_removal_of_new_target_is_reported_and_other_output_is_restored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "new.xlsx"
            second = root / "existing.kml"
            second.write_text("old-kml", encoding="utf-8")
            real_replace = os.replace
            real_unlink = Path.unlink

            def fail_second_commit(source, target):
                if Path(target) == second and ".part" in Path(source).name:
                    raise OSError("commit failure")
                return real_replace(source, target)

            def deny_new_removal(path, *args, **kwargs):
                if path == first:
                    raise PermissionError("new file locked")
                return real_unlink(path, *args, **kwargs)

            with (
                patch(
                    "runway_path_builder.exporters.output_transaction.os.replace",
                    side_effect=fail_second_commit,
                ),
                patch.object(Path, "unlink", deny_new_removal),
                self.assertRaises(OutputRecoveryError) as caught,
            ):
                write_output_group(self._new_pair(first, second))
            self.assertTrue(first.is_file())
            self.assertIn(str(first.resolve()), str(caught.exception))
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")

    def test_success_with_cleanup_failure_returns_paths_and_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            real_unlink = Path.unlink

            def deny_backup_removal(path, *args, **kwargs):
                if path.suffix == ".rollback":
                    raise PermissionError("backup locked")
                return real_unlink(path, *args, **kwargs)

            with patch.object(Path, "unlink", deny_backup_removal):
                result = write_output_group(self._new_pair(first, second))

            self.assertIsInstance(result, OutputWriteResult)
            self.assertEqual(result, [first, second])
            self.assertEqual(first.read_text(encoding="utf-8"), "new-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "new-kml")
            self.assertEqual(len(result.cleanup_warnings), 2)
            self.assertEqual(len(list(root.glob("*.rollback"))), 2)

    def test_cancel_before_commit_keeps_old_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            cancelled = False

            def writer(path):
                nonlocal cancelled
                path.write_text("new-xlsx", encoding="utf-8")
                cancelled = True

            with self.assertRaises(InterruptedError):
                write_output_group(
                    [(first, writer), self._new_pair(first, second)[1]],
                    cancel_check=lambda: cancelled,
                )
            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")
            self.assertEqual(set(root.iterdir()), {first, second})

    def test_cancel_between_commits_restores_old_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            real_replace = os.replace
            cancelled = False

            def cancel_after_first_commit(source, target):
                nonlocal cancelled
                result = real_replace(source, target)
                if Path(target) == first and ".part" in Path(source).name:
                    cancelled = True
                return result

            with (
                patch(
                    "runway_path_builder.exporters.output_transaction.os.replace",
                    side_effect=cancel_after_first_commit,
                ),
                self.assertRaises(InterruptedError),
            ):
                write_output_group(
                    self._new_pair(first, second), cancel_check=lambda: cancelled,
                )
            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")
            self.assertEqual(set(root.iterdir()), {first, second})

    def test_duplicate_resolved_target_is_rejected_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "output.xlsx"
            writes = []
            with self.assertRaisesRegex(ValueError, "重复"):
                write_output_group([
                    (target, lambda path: writes.append(path)),
                    (target.parent / "child" / ".." / target.name, lambda path: writes.append(path)),
                ])
            self.assertEqual(writes, [])
            self.assertEqual(list(target.parent.iterdir()), [])

    def test_success_commits_complete_group_without_temporary_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first, second = self._old_pair(root)
            result = write_output_group(self._new_pair(first, second))
            self.assertEqual(result, [first, second])
            self.assertEqual(result.cleanup_warnings, ())
            self.assertEqual(first.read_text(encoding="utf-8"), "new-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "new-kml")
            self.assertEqual(set(root.iterdir()), {first, second})

    @staticmethod
    def _old_pair(root):
        first, second = root / "result.xlsx", root / "result.kml"
        first.write_text("old-xlsx", encoding="utf-8")
        second.write_text("old-kml", encoding="utf-8")
        return first, second

    @staticmethod
    def _new_pair(first, second):
        return [
            (first, lambda path: path.write_text("new-xlsx", encoding="utf-8")),
            (second, lambda path: path.write_text("new-kml", encoding="utf-8")),
        ]

    def test_writer_failure_keeps_entire_existing_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "result.xlsx"
            second = root / "result.kml"
            first.write_text("old-xlsx", encoding="utf-8")
            second.write_text("old-kml", encoding="utf-8")

            def write_first(path: Path):
                path.write_text("new-xlsx", encoding="utf-8")

            def fail_second(_path: Path):
                raise OSError("simulated export failure")

            with self.assertRaises(OSError):
                write_output_group([(first, write_first), (second, fail_second)])

            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")
            self.assertFalse(list(root.glob("*.part.*")))

    def test_commit_failure_rolls_back_every_replaced_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = root / "result.xlsx"
            second = root / "result.kml"
            first.write_text("old-xlsx", encoding="utf-8")
            second.write_text("old-kml", encoding="utf-8")
            real_replace = os.replace

            def replace_with_failure(source, target):
                source_path = Path(source)
                target_path = Path(target)
                if target_path == second and ".part" in source_path.name:
                    raise OSError("simulated commit failure")
                return real_replace(source, target)

            with patch(
                "runway_path_builder.exporters.output_transaction.os.replace",
                side_effect=replace_with_failure,
            ), self.assertRaises(OSError):
                write_output_group(
                    [
                        (first, lambda path: path.write_text("new-xlsx", encoding="utf-8")),
                        (second, lambda path: path.write_text("new-kml", encoding="utf-8")),
                    ]
                )

            self.assertEqual(first.read_text(encoding="utf-8"), "old-xlsx")
            self.assertEqual(second.read_text(encoding="utf-8"), "old-kml")


if __name__ == "__main__":
    unittest.main()
