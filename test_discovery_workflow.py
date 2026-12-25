import unittest
import tempfile

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database
import discovery

from collector import AO3HTTPError


class DiscoveryWorkflowTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.db_patch = patch.object(
            database,
            "DATABASE_NAME",
            Path(self.temp_dir.name) / "test.db",
        )

        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)

        database.initialize_database()

        self.fetch_patch = patch(
            "discovery.fetch_user_works"
        )

        self.mock_fetch = self.fetch_patch.start()
        self.addCleanup(self.fetch_patch.stop)

        self.register_patch = patch(
            "discovery.register_discovered_works",
            wraps=database.register_discovered_works,
        )

        self.mock_register = self.register_patch.start()
        self.addCleanup(self.register_patch.stop)

        self.now = datetime.now(timezone.utc)

        self.work = {
            "ao3_work_id": 123,
            "title": "Test Work",
            "url": (
                "https://archiveofourown.org/works/123"
            ),
        }

        self.mock_fetch.return_value = [self.work]

    def test_backoff_progression(self):
        expected_hours = [1, 2, 4, 8, 16, 24, 24]

        for count, hours in enumerate(
            expected_hours, start=1
        ):
            with self.subTest(count=count):
                retry = (
                    discovery.calculate_discovery_retry_after(
                        count,
                        now=self.now,
                    )
                )

                self.assertEqual(
                    retry,
                    self.now + timedelta(hours=hours),
                )

    def test_longer_server_delay_honored(self):
        retry = (
            discovery.calculate_discovery_retry_after(
                1,
                server_retry_after=172800,
                now=self.now,
            )
        )

        self.assertEqual(
            retry,
            self.now + timedelta(days=2),
        )

    def test_shorter_server_delay(self):
        retry = (
            discovery.calculate_discovery_retry_after(
                1,
                server_retry_after=60,
                now=self.now,
            )
        )

        self.assertEqual(
            retry,
            self.now + timedelta(hours=1),
        )

    def test_429_records_failure(self):
        self.mock_fetch.side_effect = AO3HTTPError(
            status_code=429,
            url="https://archiveofourown.org/works/search",
            retry_after=7200,
        )

        result = discovery.discover_and_add_new_works()
        state = database.get_discovery_state()

        self.assertEqual(result["status"], "failed")

        self.assertEqual(
            state["discovery_failure_count"], 1
        )

        retry = datetime.fromisoformat(
            state["discovery_retry_after"]
        )

        self.assertGreaterEqual(
            retry,
            self.now + timedelta(hours=2),
        )

        self.assertIsNotNone(
            state["last_discovery_attempt"]
        )

        self.assertIsNone(
            state["last_successful_discovery"]
        )

        self.mock_register.assert_not_called()

    def test_active_cooldown_skips_request(self):
        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=(
                self.now + timedelta(hours=1)
            ),
        )

        before = database.get_discovery_state()

        result = discovery.discover_and_add_new_works()

        after = database.get_discovery_state()

        self.assertEqual(result["status"], "skipped")
        self.assertEqual(before, after)

        self.mock_fetch.assert_not_called()
        self.mock_register.assert_not_called()

    def test_recovery_resets_cooldown(self):
        database.add_work(123, "Test Work")

        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=(
                self.now - timedelta(seconds=1)
            ),
        )

        result = discovery.discover_and_add_new_works()
        state = database.get_discovery_state()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["new"], 0)

        self.assertEqual(
            state["discovery_failure_count"], 0
        )

        self.assertIsNone(
            state["discovery_retry_after"]
        )

        self.assertIsNotNone(
            state["last_successful_discovery"]
        )

        self.mock_fetch.assert_called_once()
        self.mock_register.assert_not_called()

    def test_successful_new_work(self):
        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["found"], 1)
        self.assertEqual(result["new"], 1)
        self.assertEqual(result["added"], 1)
        self.assertEqual(result["failed"], 0)

        self.mock_register.assert_called_once_with(
            [self.work]
        )

    def test_registration_failure(self):
        self.mock_register.side_effect = RuntimeError(
            "Simulated database registration failure"
        )

        result = discovery.discover_and_add_new_works()
        state = database.get_discovery_state()

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["new"], 1)
        self.assertEqual(result["added"], 0)
        self.assertEqual(result["failed"], 1)

        self.assertEqual(
            state["discovery_failure_count"], 1
        )

        self.assertIsNotNone(
            state["discovery_retry_after"]
        )

        self.assertIsNone(
            state["last_successful_discovery"]
        )

        self.assertEqual(
            database.get_all_works(),
            [],
        )

    def test_multiple_new_works_registered_together(self):
        second_work = {
            "ao3_work_id": 456,
            "title": "Second Work",
            "url": (
                "https://archiveofourown.org/works/456"
            ),
        }

        self.mock_fetch.return_value = [
            self.work,
            second_work,
        ]

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["new"], 2)
        self.assertEqual(result["added"], 2)
        self.assertEqual(result["failed"], 0)

        self.mock_register.assert_called_once_with([
            self.work,
            second_work,
        ])

        self.assertEqual(
            len(database.get_all_works()),
            2,
        )

    def test_unexpected_empty_listing(self):
        database.add_work(123, "Test Work")

        self.mock_fetch.return_value = []

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "failed")

        self.assertIn(
            "zero parsed works",
            result["error"],
        )

        self.mock_register.assert_not_called()

    def test_timeout_records_failure(self):
        self.mock_fetch.side_effect = RuntimeError(
            "Simulated read timeout"
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "failed")

        self.assertIn(
            "Simulated read timeout",
            result["error"],
        )

        self.mock_register.assert_not_called()


if __name__ == "__main__":
    unittest.main()