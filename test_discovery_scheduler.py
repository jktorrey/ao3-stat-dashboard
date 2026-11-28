import unittest
import tempfile

from contextlib import nullcontext
from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database
import discovery
import scheduled_collection as scheduler

from collection_lock import CollectionAlreadyRunning


class DiscoverySchedulerTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        db_patch = patch.object(
            database,
            "DATABASE_NAME",
            Path(self.temp_dir.name) / "test.db",
        )

        db_patch.start()
        self.addCleanup(db_patch.stop)

        database.initialize_database()

        self.now = datetime.now(timezone.utc)

        self.mock_collection = self.start_patch(
            "scheduled_collection.collect_all_stats"
        )

        self.mock_collection.return_value = {
            "saved": 7,
            "failed": 0,
        }

        self.mock_discovery = self.start_patch(
            "scheduled_collection.discover_and_add_new_works"
        )

        self.mock_discovery.return_value = {
            "status": "success",
            "found": 7,
            "new": 0,
            "added": 0,
            "failed": 0,
        }

        self.mock_backup = self.start_patch(
            "scheduled_collection.backup_database"
        )

        self.mock_lock = self.start_patch(
            "scheduled_collection.collection_lock"
        )

        self.mock_lock.side_effect = (
            lambda: nullcontext()
        )

        self.start_patch(
            "scheduled_collection.reset_ao3_transport_state"
        )

        self.start_patch(
            "scheduled_collection.close_browser_session"
        )

    def start_patch(self, target):
        patcher = patch(target)
        mocked = patcher.start()

        self.addCleanup(patcher.stop)

        return mocked

    def test_both_operations_due(self):
        scheduler.run()

        self.mock_collection.assert_called_once()
        self.mock_discovery.assert_called_once()

        self.assertIsNotNone(
            database.get_last_scheduled_collection()
        )

    def test_neither_operation_due(self):
        database.set_last_scheduled_collection(
            self.now
        )

        database.record_discovery_success(
            self.now
        )

        scheduler.run()

        self.mock_collection.assert_not_called()
        self.mock_discovery.assert_not_called()
        self.mock_backup.assert_not_called()

    def test_collection_only(self):
        database.record_discovery_success(
            self.now
        )

        scheduler.run()

        self.mock_collection.assert_called_once()
        self.mock_discovery.assert_not_called()

    def test_discovery_only(self):
        database.set_last_scheduled_collection(
            self.now
        )

        scheduler.run()

        self.mock_collection.assert_not_called()
        self.mock_discovery.assert_called_once()

        self.assertEqual(
            database.get_last_scheduled_collection(),
            self.now,
        )

    def test_discovery_during_collection_cooldown(self):
        collection_retry = (
            self.now + timedelta(hours=1)
        )

        database.set_collection_retry_after(
            collection_retry
        )

        scheduler.run()

        self.mock_collection.assert_not_called()
        self.mock_discovery.assert_called_once()

        self.assertEqual(
            database.get_collection_retry_after(),
            collection_retry,
        )

    def test_collection_during_discovery_cooldown(self):
        discovery_retry = (
            self.now + timedelta(hours=1)
        )

        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=discovery_retry,
        )

        before = database.get_discovery_state()

        scheduler.run()

        self.mock_collection.assert_called_once()
        self.mock_discovery.assert_not_called()

        self.assertEqual(
            database.get_discovery_state(),
            before,
        )

    def test_expired_discovery_cooldown(self):
        database.set_last_scheduled_collection(
            self.now
        )

        database.record_discovery_success(
            self.now
        )

        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=(
                self.now - timedelta(seconds=1)
            ),
        )

        scheduler.run()

        self.mock_collection.assert_not_called()
        self.mock_discovery.assert_called_once()

    def test_expired_collection_cooldown(self):
        database.set_last_scheduled_collection(
            self.now
        )

        database.record_discovery_success(
            self.now
        )

        database.set_collection_retry_after(
            self.now - timedelta(seconds=1)
        )

        scheduler.run()

        self.mock_collection.assert_called_once()
        self.mock_discovery.assert_not_called()

        self.assertIsNone(
            database.get_collection_retry_after()
        )

    def test_discovery_interval_independent(self):
        database.set_collection_interval(24)

        database.set_last_scheduled_collection(
            self.now
        )

        database.record_discovery_success(
            self.now - timedelta(hours=7)
        )

        scheduler.run()

        self.mock_collection.assert_not_called()
        self.mock_discovery.assert_called_once()

    def test_collection_failure_updates_only_collection(self):
        database.record_discovery_success(
            self.now
        )

        before = database.get_discovery_state()

        self.mock_collection.return_value = {
            "saved": 0,
            "failed": 7,
        }

        scheduler.run()

        self.assertIsNotNone(
            database.get_collection_retry_after()
        )

        self.assertIsNone(
            database.get_last_scheduled_collection()
        )

        self.assertEqual(
            database.get_discovery_state(),
            before,
        )

    def test_manual_collection_preserved(self):
        database.set_last_scheduled_collection(
            self.now
        )

        database.record_discovery_success(
            self.now
        )

        scheduler.run_collection_cycle(
            trigger="manual"
        )

        self.mock_collection.assert_called_once()
        self.mock_discovery.assert_called_once()

    def test_lock_conflict(self):
        self.mock_lock.side_effect = (
            CollectionAlreadyRunning(
                "Simulated active lock"
            )
        )

        scheduler.run()

        self.mock_collection.assert_not_called()
        self.mock_discovery.assert_not_called()
        self.mock_backup.assert_not_called()

    def test_standalone_discovery_lock_conflict(self):
        with patch(
            "discovery.collection_lock",
            side_effect=CollectionAlreadyRunning(
                "Simulated active lock"
            ),
        ), patch(
            "discovery.discover_and_add_new_works"
        ) as mock_discover:

            discovery.main()

            mock_discover.assert_not_called()


if __name__ == "__main__":
    unittest.main()