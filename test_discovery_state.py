import unittest
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database


class DiscoveryStateTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.db_path = (
            Path(self.temp_dir.name) / "test.db"
        )

        self.db_patch = patch.object(
            database,
            "DATABASE_NAME",
            self.db_path,
        )

        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)

        database.initialize_database()

        self.now = datetime(
            2026, 11, 28, 12, 0,
            tzinfo=timezone.utc,
        )

    def test_initial_state(self):
        state = database.get_discovery_state()

        self.assertEqual(
            state,
            database.DISCOVERY_DEFAULTS,
        )

    def test_record_attempt(self):
        database.record_discovery_attempt(self.now)

        state = database.get_discovery_state()

        self.assertEqual(
            state["last_discovery_attempt"],
            self.now.isoformat(),
        )

        self.assertIsNone(
            state["last_successful_discovery"]
        )

    def test_record_failure(self):
        retry = self.now + timedelta(hours=1)

        count = database.record_discovery_failure(
            error="HTTP 429",
            retry_after=retry,
            timestamp=self.now,
        )

        state = database.get_discovery_state()

        self.assertEqual(count, 1)

        self.assertEqual(
            state["discovery_failure_count"], 1
        )

        self.assertEqual(
            state["last_discovery_error"],
            "HTTP 429",
        )

        self.assertEqual(
            state["last_discovery_failure"],
            self.now.isoformat(),
        )

        self.assertEqual(
            state["discovery_retry_after"],
            retry.isoformat(),
        )

    def test_consecutive_failures(self):
        for attempt in range(1, 4):
            count = database.record_discovery_failure(
                error="HTTP 429",
                retry_after=(
                    self.now + timedelta(hours=attempt)
                ),
                timestamp=self.now,
            )

            self.assertEqual(count, attempt)

        state = database.get_discovery_state()

        self.assertEqual(
            state["discovery_failure_count"], 3
        )

    def test_success_resets_cooldown(self):
        database.record_discovery_failure(
            error="HTTP 503",
            retry_after=(
                self.now + timedelta(hours=1)
            ),
            timestamp=self.now,
        )

        success_time = self.now + timedelta(hours=2)

        database.record_discovery_success(success_time)

        state = database.get_discovery_state()

        self.assertEqual(
            state["discovery_failure_count"], 0
        )

        self.assertIsNone(
            state["discovery_retry_after"]
        )

        self.assertEqual(
            state["last_successful_discovery"],
            success_time.isoformat(),
        )

        # Preserve historical failure information.
        self.assertEqual(
            state["last_discovery_error"],
            "HTTP 503",
        )

    def test_database_reinitialization(self):
        database.record_discovery_failure(
            error="Read timeout",
            retry_after=(
                self.now + timedelta(hours=1)
            ),
            timestamp=self.now,
        )

        before = database.get_discovery_state()

        database.initialize_database()

        after = database.get_discovery_state()

        self.assertEqual(before, after)

    def test_collection_state_is_independent(self):
        collection_retry = (
            self.now + timedelta(minutes=30)
        )

        database.set_collection_retry_after(
            collection_retry
        )

        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=(
                self.now + timedelta(hours=1)
            ),
            timestamp=self.now,
        )

        database.record_discovery_success(self.now)

        self.assertEqual(
            database.get_collection_retry_after(),
            collection_retry,
        )


if __name__ == "__main__":
    unittest.main()