"""Metadata lock initialization must not grow files or weaken exclusion."""

import multiprocessing
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from runway_path_builder.storage.atomic_json import metadata_lock


def increment_under_lock(path, start):
    if not start.wait(5):
        raise RuntimeError("test start timed out")
    with metadata_lock(path):
        value = int(path.read_text()) if path.exists() else 0
        time.sleep(.05)
        path.write_text(str(value + 1))


class MetadataLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "metadata.json"
        self.lock = self.path.with_name("metadata.json.lock")

    def test_repeated_locks_only_initialize_an_empty_file(self):
        for initial in (None, b"", b"0", b"0" * 100):
            with self.subTest(initial_size=None if initial is None else len(initial)):
                if initial is None:
                    self.lock.unlink(missing_ok=True)
                else:
                    self.lock.write_bytes(initial)
                for _ in range(100):
                    with metadata_lock(self.path):
                        pass
                self.assertEqual(self.lock.read_bytes(), initial or b"0")

    def test_business_exception_releases_the_lock(self):
        with self.assertRaisesRegex(ValueError, "failed"):
            with metadata_lock(self.path):
                raise ValueError("failed")
        with metadata_lock(self.path):
            self.path.write_text("saved")
        self.assertEqual(self.lock.read_bytes(), b"0")

    def test_concurrent_first_use_initializes_once_and_serializes_updates(self):
        context = multiprocessing.get_context("spawn")
        start = context.Event()
        processes = [context.Process(target=increment_under_lock, args=(self.path, start)) for _ in range(2)]
        try:
            for process in processes:
                process.start()
            start.set()
            for process in processes:
                process.join(10)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(self.path.read_text(), "2")
            self.assertEqual(self.lock.read_bytes(), b"0")
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(5)
                process.close()


if __name__ == "__main__":
    unittest.main()
