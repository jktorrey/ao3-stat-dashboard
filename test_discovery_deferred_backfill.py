import tempfile
import unittest

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database
import discovery

from collector import AO3HTTPError


class DeferredDiscoveryBackfillTests(unittest.TestCase):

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

        self.url = (
            "https://archiveofourown.org/works/123"
        )

        database.register_discovered_works([
            {
                "ao3_work_id": 123,
                "title": "Test Work",
            },
        ])

        self.work_id = (
            database.get_work_by_ao3_id(123)[0]
        )

        self.stats = {
            "hits": 100,
            "chapters_published": 1,
            "chapters_total": 1,
            "published_date": "2026-12-01",
        }

        self.chapter_two = {
            "chapter_number": 2,
            "title": "Second Chapter",
            "published_date": "2026-12-08",
        }

        self.chapter_three = {
            "chapter_number": 3,
            "title": "Third Chapter",
            "published_date": "2026-12-15",
        }

        self.metadata_patch = patch(
            "discovery.fetch_chapter_metadata"
        )

        self.mock_metadata = self.metadata_patch.start()
        self.addCleanup(self.metadata_patch.stop)

        self.mock_metadata.return_value = []

    def run_backfill(self):
        return discovery.backfill_pending_discovery_events(
            self.work_id,
            self.url,
            self.stats,
        )

    def is_pending(self):
        return database.is_discovery_backfill_pending(
            self.work_id
        )

    def test_single_chapter_initialization(self):
        created = self.run_backfill()

        self.assertEqual(created, 1)
        self.assertFalse(self.is_pending())

        self.assertTrue(
            database.event_type_exists(
                self.work_id,
                "work_published",
            )
        )

        self.assertFalse(
            database.event_type_exists(
                self.work_id,
                "work_completed",
            )
        )

        self.mock_metadata.assert_not_called()

    def test_multichapter_completed_work(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 2

        self.mock_metadata.return_value = [
            self.chapter_two,
        ]

        created = self.run_backfill()

        self.assertEqual(created, 3)
        self.assertFalse(self.is_pending())

        self.assertTrue(
            database.chapter_event_exists(
                self.work_id,
                2,
            )
        )

        self.assertTrue(
            database.event_type_exists(
                self.work_id,
                "work_completed",
            )
        )

        self.mock_metadata.assert_called_once_with(
            self.url,
            max_attempts=1,
        )

    def test_metadata_failure_and_recovery(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_metadata.side_effect = AO3HTTPError(
            status_code=429,
            url=self.url,
            retry_after=7200,
        )

        created = self.run_backfill()

        self.assertEqual(created, 1)
        self.assertTrue(self.is_pending())

        retry_after = (
            database.get_discovery_backfill_retry_after(
                self.work_id
            )
        )

        self.assertIsNotNone(retry_after)

        self.assertGreater(
            retry_after,
            datetime.now(timezone.utc),
        )

        created = self.run_backfill()

        self.assertEqual(created, 0)
        self.assertTrue(self.is_pending())
        self.mock_metadata.assert_called_once()

        database.set_discovery_backfill_retry_after(
            self.work_id,
            datetime.now(timezone.utc)
            - timedelta(seconds=1),
        )

        self.mock_metadata.side_effect = None

        self.mock_metadata.return_value = [
            self.chapter_two,
        ]

        created = self.run_backfill()

        self.assertEqual(created, 1)
        self.assertFalse(self.is_pending())

        self.assertIsNone(
            database.get_discovery_backfill_retry_after(
                self.work_id
            )
        )

        self.assertEqual(
            len(database.get_events_for_work(
                self.work_id
            )),
            2,
        )

    def test_empty_metadata_remains_pending(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_metadata.return_value = []

        created = self.run_backfill()

        self.assertEqual(created, 1)
        self.assertTrue(self.is_pending())

        self.assertFalse(
            database.chapter_event_exists(
                self.work_id,
                2,
            )
        )

    def test_partial_metadata_recovers_without_duplicates(self):
        self.stats["chapters_published"] = 3
        self.stats["chapters_total"] = 4

        self.mock_metadata.return_value = [
            self.chapter_two,
        ]

        first = self.run_backfill()

        self.assertEqual(first, 2)
        self.assertTrue(self.is_pending())

        self.mock_metadata.return_value = [
            self.chapter_two,
            self.chapter_three,
        ]

        second = self.run_backfill()

        self.assertEqual(second, 1)
        self.assertFalse(self.is_pending())

        third = self.run_backfill()

        self.assertEqual(third, 0)

        self.assertEqual(
            len(database.get_events_for_work(
                self.work_id
            )),
            3,
        )

        self.assertEqual(
            self.mock_metadata.call_count,
            2,
        )

    def test_missing_publication_date_remains_pending(self):
        self.stats["published_date"] = None

        created = self.run_backfill()

        self.assertEqual(created, 0)
        self.assertTrue(self.is_pending())

        self.stats["published_date"] = "2026-12-01"

        created = self.run_backfill()

        self.assertEqual(created, 1)
        self.assertFalse(self.is_pending())

        self.mock_metadata.assert_not_called()

    def test_unknown_chapter_count_remains_pending(self):
        self.stats["chapters_published"] = None

        created = self.run_backfill()

        self.assertEqual(created, 1)
        self.assertTrue(self.is_pending())

        self.mock_metadata.assert_not_called()

    def test_manual_work_not_automatically_backfilled(self):
        database.add_work(
            456,
            "Manual Work",
        )

        manual_id = (
            database.get_work_by_ao3_id(456)[0]
        )

        created = (
            discovery.backfill_pending_discovery_events(
                manual_id,
                "https://archiveofourown.org/works/456",
                self.stats,
            )
        )

        self.assertEqual(created, 0)

        self.assertEqual(
            database.get_events_for_work(manual_id),
            [],
        )

        self.mock_metadata.assert_not_called()


if __name__ == "__main__":
    unittest.main()