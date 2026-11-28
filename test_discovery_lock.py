import os
import subprocess
import sys
import tempfile
import time
import unittest

from pathlib import Path
from unittest.mock import patch

import collection_lock

from collection_lock import (
    CollectionAlreadyRunning,
)


CHILD_LOCK_SCRIPT = """
import sys
import time

from pathlib import Path

import collection_lock

collection_lock.LOCK_PATH = Path(sys.argv[1])
ready_path = Path(sys.argv[2])

try:
    with collection_lock.collection_lock():
        ready_path.write_text(
            "LOCKED",
            encoding="utf-8",
        )

        time.sleep(60)

except collection_lock.CollectionAlreadyRunning:
    sys.exit(2)
"""


CHILD_ATTEMPT_SCRIPT = """
import sys

from pathlib import Path

import collection_lock

collection_lock.LOCK_PATH = Path(sys.argv[1])

try:
    with collection_lock.collection_lock():
        sys.exit(0)

except collection_lock.CollectionAlreadyRunning:
    sys.exit(2)
"""


class CollectionLockTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()

        self.addCleanup(
            self.temp_dir.cleanup
        )

        self.lock_path = (
            Path(self.temp_dir.name)
            / "test.lock"
        )

        self.ready_path = (
            Path(self.temp_dir.name)
            / "child_ready.txt"
        )

        self.project_dir = (
            Path(collection_lock.__file__)
            .resolve()
            .parent
        )

        self.lock_patch = patch.object(
            collection_lock,
            "LOCK_PATH",
            self.lock_path,
        )

        self.lock_patch.start()

        self.addCleanup(
            self.lock_patch.stop
        )

    def stop_child(self, process):
        if process.poll() is None:
            process.kill()

        process.wait(timeout=10)

    def start_lock_holder(self):
        if self.ready_path.exists():
            self.ready_path.unlink()

        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                CHILD_LOCK_SCRIPT,
                str(self.lock_path),
                str(self.ready_path),
            ],
            cwd=self.project_dir,
        )

        self.addCleanup(
            self.stop_child,
            process,
        )

        deadline = time.monotonic() + 10

        while time.monotonic() < deadline:
            if self.ready_path.exists():
                return process

            if process.poll() is not None:
                self.fail(
                    "Child process exited before "
                    "acquiring the lock."
                )

            time.sleep(0.05)

        self.fail(
            "Child process did not acquire "
            "the lock within 10 seconds."
        )

    def attempt_lock_in_child(self):
        return subprocess.run(
            [
                sys.executable,
                "-c",
                CHILD_ATTEMPT_SCRIPT,
                str(self.lock_path),
            ],
            cwd=self.project_dir,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_normal_lock_acquisition(self):
        with collection_lock.collection_lock():
            self.assertTrue(
                self.lock_path.exists()
            )

    def test_lock_released_after_completion(self):
        with collection_lock.collection_lock():
            pass

        with collection_lock.collection_lock():
            pass

    def test_lock_released_after_exception(self):
        with self.assertRaisesRegex(
            RuntimeError,
            "Simulated failure",
        ):
            with collection_lock.collection_lock():
                raise RuntimeError(
                    "Simulated failure"
                )

        with collection_lock.collection_lock():
            pass

    def test_existing_unlocked_file_is_reusable(self):
        self.lock_path.write_text(
            "Previous lock file",
            encoding="utf-8",
        )

        with collection_lock.collection_lock():
            pass

    def test_lock_file_persists_after_release(self):
        with collection_lock.collection_lock():
            pass

        self.assertTrue(
            self.lock_path.exists()
        )

    def test_child_cannot_acquire_parent_lock(self):
        with collection_lock.collection_lock():
            result = self.attempt_lock_in_child()

            self.assertEqual(
                result.returncode,
                2,
                result.stderr,
            )

    def test_parent_cannot_acquire_child_lock(self):
        self.start_lock_holder()

        with self.assertRaises(
            CollectionAlreadyRunning
        ):
            with collection_lock.collection_lock():
                self.fail(
                    "Acquired an already-held lock."
                )

    def test_lock_released_after_process_termination(self):
        process = self.start_lock_holder()

        with self.assertRaises(
            CollectionAlreadyRunning
        ):
            with collection_lock.collection_lock():
                pass

        process.kill()
        process.wait(timeout=10)

        with collection_lock.collection_lock():
            pass

    def test_old_file_remains_locked(self):
        old_time = (
            time.time() - (48 * 60 * 60)
        )

        self.lock_path.touch()

        os.utime(
            self.lock_path,
            (old_time, old_time),
        )

        with collection_lock.collection_lock():
            result = self.attempt_lock_in_child()

            self.assertEqual(
                result.returncode,
                2,
                result.stderr,
            )

    def test_child_can_acquire_released_lock(self):
        with collection_lock.collection_lock():
            pass

        result = self.attempt_lock_in_child()

        self.assertEqual(
            result.returncode,
            0,
            result.stderr,
        )


if __name__ == "__main__":
    unittest.main()