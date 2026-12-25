import sqlite3
import tempfile
import unittest

from pathlib import Path
from unittest.mock import patch

import database


class DiscoveryDeferredStateTests(unittest.TestCase):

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

        self.works = [
            {
                "ao3_work_id": 123,
                "title": "First Test Work",
            },
            {
                "ao3_work_id": 456,
                "title": "Second Test Work",
            },
        ]

    def test_register_multiple_works_without_snapshots(self):
        added = database.register_discovered_works(
            self.works
        )

        self.assertEqual(added, 2)
        self.assertEqual(
            len(database.get_all_works()),
            2,
        )

        for work in self.works:
            saved = database.get_work_by_ao3_id(
                work["ao3_work_id"]
            )

            self.assertIsNotNone(saved)

            work_id = saved[0]

            self.assertTrue(
                database.is_discovery_backfill_pending(
                    work_id
                )
            )

            self.assertEqual(
                database.get_snapshots_for_work(work_id),
                [],
            )

            self.assertEqual(
                database.get_events_for_work(work_id),
                [],
            )

    def test_repeated_registration_no_duplicates(self):
        first = database.register_discovered_works(
            self.works
        )

        second = database.register_discovered_works(
            self.works
        )

        self.assertEqual(first, 2)
        self.assertEqual(second, 0)

        self.assertEqual(
            len(database.get_all_works()),
            2,
        )

    def test_existing_manual_work_preserved(self):
        database.add_work(
            123,
            "Existing Manual Work",
        )

        work_id = database.get_work_by_ao3_id(123)[0]

        database.save_snapshot(
            work_id,
            {"hits": 100},
            source="manual",
        )

        database.add_event(
            work_id=work_id,
            occurred_at="2026-12-01T05:00:00+00:00",
            event_type="work_published",
        )

        original_work = database.get_work_by_ao3_id(123)

        original_snapshots = (
            database.get_snapshots_for_work(work_id)
        )

        original_events = (
            database.get_events_for_work(work_id)
        )

        added = database.register_discovered_works(
            self.works
        )

        self.assertEqual(added, 1)

        self.assertEqual(
            database.get_work_by_ao3_id(123),
            original_work,
        )

        self.assertEqual(
            database.get_snapshots_for_work(work_id),
            original_snapshots,
        )

        self.assertEqual(
            database.get_events_for_work(work_id),
            original_events,
        )

        self.assertFalse(
            database.is_discovery_backfill_pending(
                work_id
            )
        )

    def test_pending_state_persists_and_clears(self):
        database.register_discovered_works(self.works)

        first_id = database.get_work_by_ao3_id(123)[0]
        second_id = database.get_work_by_ao3_id(456)[0]

        database.initialize_database()

        self.assertTrue(
            database.is_discovery_backfill_pending(
                first_id
            )
        )

        database.mark_discovery_backfill_complete(
            first_id
        )

        database.initialize_database()

        self.assertFalse(
            database.is_discovery_backfill_pending(
                first_id
            )
        )

        self.assertTrue(
            database.is_discovery_backfill_pending(
                second_id
            )
        )

        database.register_discovered_works(self.works)

        self.assertFalse(
            database.is_discovery_backfill_pending(
                first_id
            )
        )

    def test_legacy_database_migration(self):
        legacy_path = (
            Path(self.temp_dir.name) / "legacy.db"
        )

        connection = sqlite3.connect(legacy_path)

        try:
            connection.execute("""
                CREATE TABLE works (
                    id INTEGER PRIMARY KEY,
                    ao3_work_id INTEGER UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL
                )
            """)

            connection.execute("""
                INSERT INTO works (
                    ao3_work_id,
                    title,
                    url
                )
                VALUES (?, ?, ?)
            """, (
                999,
                "Legacy Work",
                "https://archiveofourown.org/works/999",
            ))

            connection.commit()

        finally:
            connection.close()

        with patch.object(
            database,
            "DATABASE_NAME",
            legacy_path,
        ):
            database.initialize_database()
            database.initialize_database()

            saved = database.get_work_by_ao3_id(999)

            self.assertIsNotNone(saved)
            self.assertEqual(saved[2], "Legacy Work")

            self.assertFalse(
                database.is_discovery_backfill_pending(
                    saved[0]
                )
            )

            self.assertEqual(
                database.register_discovered_works(
                    self.works
                ),
                2,
            )

            self.assertEqual(
                len(database.get_all_works()),
                3,
            )

    def test_batch_registration_rolls_back_on_failure(self):
        invalid_batch = [
            self.works[0],
            {
                "ao3_work_id": 456,
            },
        ]

        with self.assertRaises(KeyError):
            database.register_discovered_works(
                invalid_batch
            )

        self.assertEqual(
            database.get_all_works(),
            [],
        )


if __name__ == "__main__":
    unittest.main()