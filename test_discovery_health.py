import unittest
import tempfile

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database
import dashboard_data

from scheduled_collection import (
    DISCOVERY_INTERVAL_HOURS,
)


class DiscoveryHealthTests(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        db_path = (
            Path(self.temp_dir.name) / "test.db"
        )

        for module in (database, dashboard_data):
            patcher = patch.object(
                module,
                "DATABASE_NAME",
                db_path,
            )

            patcher.start()
            self.addCleanup(patcher.stop)

        database.initialize_database()

        self.now = datetime.now(timezone.utc)

    def test_initial_health(self):
        health = dashboard_data.get_discovery_health(
            now=self.now
        )

        self.assertEqual(
            health["status"],
            "never_run",
        )

        self.assertEqual(
            health["discovery_failure_count"],
            0,
        )

        self.assertIsNone(
            health["next_discovery_attempt"]
        )

    def test_healthy_discovery(self):
        database.record_discovery_attempt(
            self.now
        )

        database.record_discovery_success(
            self.now
        )

        health = dashboard_data.get_discovery_health(
            now=self.now
        )

        self.assertEqual(
            health["status"],
            "healthy",
        )

        expected = self.now + timedelta(
            hours=DISCOVERY_INTERVAL_HOURS
        )

        self.assertEqual(
            health["next_discovery_attempt"],
            expected.isoformat(),
        )

    def test_normal_discovery_due(self):
        database.record_discovery_success(
            self.now - timedelta(
                hours=DISCOVERY_INTERVAL_HOURS + 1
            )
        )

        health = dashboard_data.get_discovery_health(
            now=self.now
        )

        self.assertEqual(
            health["status"],
            "due",
        )

    def test_active_cooldown(self):
        retry = self.now + timedelta(hours=2)

        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=retry,
            timestamp=self.now,
        )

        health = dashboard_data.get_discovery_health(
            now=self.now
        )

        self.assertEqual(
            health["status"],
            "cooldown",
        )

        self.assertEqual(
            health["next_discovery_attempt"],
            retry.isoformat(),
        )

        self.assertEqual(
            health["discovery_failure_count"],
            1,
        )

    def test_expired_cooldown(self):
        database.record_discovery_failure(
            error="HTTP 503",
            retry_after=(
                self.now - timedelta(minutes=1)
            ),
        )

        health = dashboard_data.get_discovery_health(
            now=self.now
        )

        self.assertEqual(
            health["status"],
            "retry_due",
        )

    def test_recovered_failure(self):
        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=(
                self.now - timedelta(minutes=1)
            ),
        )

        database.record_discovery_success(
            self.now
        )

        health = dashboard_data.get_discovery_health(
            now=self.now
        )

        self.assertEqual(
            health["status"],
            "healthy",
        )

        self.assertEqual(
            health["discovery_failure_count"],
            0,
        )

        self.assertEqual(
            health["last_discovery_error"],
            "HTTP 429",
        )

    def test_collection_success_does_not_mask_failure(self):
        database.set_last_scheduled_collection(
            self.now
        )

        database.record_discovery_failure(
            error="HTTP 429",
            retry_after=(
                self.now + timedelta(hours=1)
            ),
        )

        health = dashboard_data.get_system_health()

        self.assertEqual(
            health["last_scheduled_collection"],
            self.now.isoformat(),
        )

        self.assertEqual(
            health["discovery"]["status"],
            "cooldown",
        )

    def test_health_read_is_non_mutating(self):
        before = database.get_discovery_state()

        dashboard_data.get_discovery_health(
            now=self.now
        )

        after = database.get_discovery_state()

        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()