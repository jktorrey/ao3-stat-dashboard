import sqlite3
import tempfile
import unittest

from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

import database
import discovery


class AtomicRegistrationTests(unittest.TestCase):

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

        self.now = datetime.now(timezone.utc)

        self.work = {
            "ao3_work_id": 123,
            "title": "Test Work",
            "url": (
                "https://archiveofourown.org/works/123"
            ),
        }

        self.stats = {
            "hits": 100,
            "kudos": 10,
            "comments": 2,
            "public_bookmarks": 3,
            "word_count": 2000,
            "chapters_published": 1,
            "chapters_total": 1,
            "published_date": "2026-11-28",
        }

    def count_rows(self, table):
        if table not in (
            "works",
            "snapshots",
            "events",
        ):
            raise ValueError(
                "Unexpected table name"
            )

        with closing(
            sqlite3.connect(self.db_path)
        ) as connection:

            return connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]

    def install_snapshot_failure_trigger(self):
        with closing(
            sqlite3.connect(self.db_path)
        ) as connection, connection:

            connection.execute("""
                CREATE TRIGGER fail_snapshot_insert
                BEFORE INSERT ON snapshots
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated snapshot insertion failure'
                    );
                END;
            """)

    def remove_snapshot_failure_trigger(self):
        with closing(
            sqlite3.connect(self.db_path)
        ) as connection, connection:

            connection.execute("""
                DROP TRIGGER IF EXISTS
                fail_snapshot_insert
            """)

    def register_test_work(self):
        return database.register_work_with_snapshot(
            ao3_work_id=self.work["ao3_work_id"],
            title=self.work["title"],
            stats=self.stats,
            collected_at=self.now,
        )

    def test_atomic_registration_success(self):
        work_id = self.register_test_work()

        self.assertIsNotNone(work_id)

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            1,
        )

        saved_work = database.get_work_by_ao3_id(
            123
        )

        self.assertEqual(
            saved_work[0],
            work_id,
        )

        snapshots = database.get_snapshots_for_work(
            work_id
        )

        self.assertEqual(
            snapshots[0][1],
            100,
        )

        self.assertEqual(
            snapshots[0][2],
            10,
        )

    def test_snapshot_failure_rolls_back_work(self):
        self.install_snapshot_failure_trigger()

        with self.assertRaises(
            sqlite3.IntegrityError
        ):
            self.register_test_work()

        self.assertEqual(
            self.count_rows("works"),
            0,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            0,
        )

        self.assertIsNone(
            database.get_work_by_ao3_id(123)
        )

    def test_failed_registration_can_be_retried(self):
        self.install_snapshot_failure_trigger()

        with self.assertRaises(
            sqlite3.IntegrityError
        ):
            self.register_test_work()

        self.remove_snapshot_failure_trigger()

        work_id = self.register_test_work()

        self.assertIsNotNone(work_id)

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            1,
        )

    def test_duplicate_registration_is_atomic(self):
        self.register_test_work()

        with self.assertRaises(
            sqlite3.IntegrityError
        ):
            self.register_test_work()

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            1,
        )

    def test_existing_data_preserved_on_failure(self):
        existing_work_id = (
            self.register_test_work()
        )

        self.install_snapshot_failure_trigger()

        with self.assertRaises(
            sqlite3.IntegrityError
        ):
            database.register_work_with_snapshot(
                ao3_work_id=456,
                title="Second Work",
                stats=self.stats,
            )

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            1,
        )

        self.assertIsNotNone(
            database.get_work_by_ao3_id(123)
        )

        self.assertIsNone(
            database.get_work_by_ao3_id(456)
        )

        snapshots = database.get_snapshots_for_work(
            existing_work_id
        )

        self.assertEqual(
            snapshots[0][1],
            100,
        )

    def test_normal_snapshot_collection_preserved(self):
        database.add_work(
            123,
            "Test Work",
        )

        saved_work = database.get_work_by_ao3_id(
            123
        )

        database.save_snapshot(
            saved_work[0],
            self.stats,
            collected_at=self.now,
        )

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            1,
        )

        snapshots = database.get_snapshots_for_work(
            saved_work[0]
        )

        self.assertEqual(
            snapshots[0][1],
            100,
        )

    def test_discovery_database_failure_records_cooldown(self):
        with closing(
            sqlite3.connect(self.db_path)
        ) as connection, connection:

            connection.execute("""
                CREATE TRIGGER fail_work_insert
                BEFORE INSERT ON works
                BEGIN
                    SELECT RAISE(
                        ABORT,
                        'Simulated work insertion failure'
                    );
                END;
            """)

        with patch(
            "discovery.fetch_user_works",
            return_value=[self.work],
        ), patch(
            "collector.fetch_ao3_page",
        ) as mock_stats:

            result = (
                discovery.discover_and_add_new_works()
            )

        self.assertEqual(
            result["status"],
            "partial",
        )

        self.assertEqual(
            result["added"],
            0,
        )

        self.assertEqual(
            result["failed"],
            1,
        )

        self.assertIn(
            "Simulated work insertion failure",
            result["error"],
        )

        self.assertEqual(
            self.count_rows("works"),
            0,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            0,
        )

        self.assertEqual(
            self.count_rows("events"),
            0,
        )

        state = database.get_discovery_state()

        self.assertEqual(
            state["discovery_failure_count"],
            1,
        )

        self.assertIsNotNone(
            state["discovery_retry_after"]
        )

        self.assertIsNone(
            state["last_successful_discovery"]
        )

        mock_stats.assert_not_called()

    def test_event_failure_preserves_registration(self):
        with patch(
            "discovery.fetch_user_works",
            return_value=[self.work],
        ):

            result = (
                discovery.discover_and_add_new_works()
            )

        self.assertEqual(
            result["status"],
            "success",
        )

        self.assertEqual(
            result["added"],
            1,
        )

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            0,
        )

        saved_work = database.get_work_by_ao3_id(
            self.work["ao3_work_id"]
        )

        work_id = saved_work[0]

        database.save_snapshot(
            work_id=work_id,
            stats=self.stats,
            source="ao3_public",
            collected_at=self.now,
        )

        with patch(
            "discovery.backfill_discovered_events",
            side_effect=RuntimeError(
                "Simulated event failure"
            ),
        ):

            with self.assertRaisesRegex(
                RuntimeError,
                "Simulated event failure",
            ):
                discovery.backfill_pending_discovery_events(
                    work_id,
                    self.work["url"],
                    self.stats,
                )

        self.assertEqual(
            self.count_rows("works"),
            1,
        )

        self.assertEqual(
            self.count_rows("snapshots"),
            1,
        )

        self.assertEqual(
            self.count_rows("events"),
            0,
        )

        self.assertTrue(
            database.is_discovery_backfill_pending(
                work_id
            )
        )


if __name__ == "__main__":
    unittest.main()