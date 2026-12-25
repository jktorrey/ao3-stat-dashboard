import sqlite3
import tempfile
import unittest

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database
import discovery
import collection

from collector import AO3HTTPError


class DeferredDiscoveryCollectionTests(unittest.TestCase):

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

        self.work = {
            "ao3_work_id": 123,
            "title": "Test Work",
            "url": (
                "https://archiveofourown.org/works/123"
            ),
        }

        with patch(
            "discovery.fetch_user_works",
            return_value=[self.work],
        ):
            discovery.discover_and_add_new_works()

        self.work_id = (
            database.get_work_by_ao3_id(123)[0]
        )

        self.stats = {
            "hits": 100,
            "kudos": 10,
            "comments": 2,
            "public_bookmarks": 3,
            "word_count": 2000,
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

        self.mock_stats = self.start_patch(
            "collection.fetch_work_stats"
        )

        self.mock_stats.return_value = self.stats

        self.mock_historical_metadata = self.start_patch(
            "discovery.fetch_chapter_metadata"
        )

        self.mock_historical_metadata.return_value = []

        self.mock_normal_metadata = self.start_patch(
            "collection.fetch_chapter_metadata"
        )

        self.mock_normal_metadata.return_value = []

    def start_patch(self, target):
        patcher = patch(target)
        mocked = patcher.start()

        self.addCleanup(patcher.stop)

        return mocked

    def collect(self):
        return collection.collect_work_stats(
            work_id=self.work_id,
            ao3_work_id=self.work["ao3_work_id"],
            title=self.work["title"],
            url=self.work["url"],
        )

    def snapshot_count(self):
        return len(
            database.get_snapshots_for_work(
                self.work_id
            )
        )

    def is_pending(self):
        return database.is_discovery_backfill_pending(
            self.work_id
        )

    def test_all_discovered_works_collected(self):
        database.register_discovered_works([
            {
                "ao3_work_id": 456,
                "title": "Second Work",
            },
        ])

        with patch("collection.time.sleep"):
            result = collection.collect_all_stats()

        self.assertEqual(result["saved"], 2)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["events_created"], 2)

        for work in database.get_all_works():
            work_id = work[0]

            snapshots = (
                database.get_snapshots_for_work(
                    work_id
                )
            )

            self.assertEqual(len(snapshots), 1)
            self.assertEqual(snapshots[0][1], 100)
            self.assertEqual(
                snapshots[0][11],
                "ao3_public",
            )

            self.assertFalse(
                database.is_discovery_backfill_pending(
                    work_id
                )
            )

        self.assertEqual(
            self.mock_stats.call_count,
            2,
        )

        self.mock_historical_metadata.assert_not_called()
        self.mock_normal_metadata.assert_not_called()

    def test_statistics_failure_preserves_pending_work(self):
        self.mock_stats.side_effect = AO3HTTPError(
            status_code=429,
            url=self.work["url"],
        )

        result = self.collect()

        self.assertEqual(result["saved"], 0)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(self.snapshot_count(), 0)
        self.assertTrue(self.is_pending())

        self.assertIsNotNone(
            database.get_work_by_ao3_id(123)
        )

        self.mock_historical_metadata.assert_not_called()

        self.mock_stats.side_effect = None

        result = self.collect()

        self.assertEqual(result["saved"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(self.snapshot_count(), 1)
        self.assertFalse(self.is_pending())

    def test_metadata_failure_preserves_snapshots_and_recovers(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_historical_metadata.side_effect = (
            AO3HTTPError(
                status_code=429,
                url=self.work["url"],
                retry_after=7200,
            )
        )

        first = self.collect()

        self.assertEqual(first["saved"], 1)
        self.assertEqual(first["failed"], 0)
        self.assertEqual(first["events_created"], 1)
        self.assertTrue(self.is_pending())
        self.assertEqual(self.snapshot_count(), 1)

        self.stats["chapters_published"] = 3

        second = self.collect()

        self.assertEqual(second["saved"], 1)
        self.assertEqual(second["events_created"], 0)
        self.assertTrue(self.is_pending())
        self.assertEqual(self.snapshot_count(), 2)

        self.mock_historical_metadata.assert_called_once()
        self.mock_normal_metadata.assert_not_called()

        database.set_discovery_backfill_retry_after(
            self.work_id,
            datetime.now(timezone.utc)
            - timedelta(seconds=1),
        )

        self.mock_historical_metadata.side_effect = None

        self.mock_historical_metadata.return_value = [
            self.chapter_two,
            self.chapter_three,
        ]

        third = self.collect()

        self.assertEqual(third["saved"], 1)
        self.assertEqual(third["failed"], 0)
        self.assertEqual(third["events_created"], 3)
        self.assertEqual(self.snapshot_count(), 3)
        self.assertFalse(self.is_pending())

        self.assertEqual(
            len(database.get_events_for_work(
                self.work_id
            )),
            4,
        )

        self.mock_normal_metadata.assert_not_called()

    def test_event_failure_preserves_snapshot(self):
        with patch(
            "discovery.backfill_discovered_events",
            side_effect=RuntimeError(
                "Simulated event failure"
            ),
        ):
            result = self.collect()

        self.assertEqual(result["saved"], 1)
        self.assertEqual(result["failed"], 0)
        self.assertEqual(result["events_created"], 0)
        self.assertEqual(self.snapshot_count(), 1)
        self.assertTrue(self.is_pending())

        recovered = self.collect()

        self.assertEqual(recovered["saved"], 1)
        self.assertEqual(recovered["events_created"], 1)
        self.assertEqual(self.snapshot_count(), 2)
        self.assertFalse(self.is_pending())

    def test_snapshot_failure_does_not_initialize_work(self):
        with patch(
            "collection.save_snapshot",
            side_effect=sqlite3.IntegrityError(
                "Simulated snapshot failure"
            ),
        ), patch(
            "collection.backfill_pending_discovery_events"
        ) as mock_backfill:

            with self.assertRaises(
                sqlite3.IntegrityError
            ):
                self.collect()

        self.assertEqual(self.snapshot_count(), 0)
        self.assertTrue(self.is_pending())

        self.assertIsNotNone(
            database.get_work_by_ao3_id(123)
        )

        mock_backfill.assert_not_called()

    def test_manual_work_normal_collection_preserved(self):
        database.add_work(
            456,
            "Manual Work",
        )

        manual = database.get_work_by_ao3_id(456)

        def collect_manual():
            return collection.collect_work_stats(
                work_id=manual[0],
                ao3_work_id=manual[1],
                title=manual[2],
                url=manual[3],
            )

        self.stats["chapters_total"] = 2

        first = collect_manual()

        self.assertEqual(first["saved"], 1)
        self.assertEqual(first["events_created"], 0)

        self.stats["chapters_published"] = 2

        self.mock_normal_metadata.return_value = [
            self.chapter_two,
        ]

        second = collect_manual()

        self.assertEqual(second["saved"], 1)
        self.assertEqual(second["events_created"], 2)

        self.assertFalse(
            database.event_type_exists(
                manual[0],
                "work_published",
            )
        )

        self.assertTrue(
            database.chapter_event_exists(
                manual[0],
                2,
            )
        )

        self.assertTrue(
            database.event_type_exists(
                manual[0],
                "work_completed",
            )
        )

        self.mock_historical_metadata.assert_not_called()

    def test_initialized_work_returns_to_normal_detection(self):
        self.stats["chapters_total"] = 3

        first = self.collect()

        self.assertEqual(first["events_created"], 1)
        self.assertFalse(self.is_pending())

        self.stats["chapters_published"] = 2

        self.mock_normal_metadata.return_value = [
            self.chapter_two,
        ]

        second = self.collect()

        self.assertEqual(second["events_created"], 1)

        self.assertTrue(
            database.chapter_event_exists(
                self.work_id,
                2,
            )
        )

        third = self.collect()

        self.assertEqual(third["events_created"], 0)

        self.assertEqual(
            len(database.get_events_for_work(
                self.work_id
            )),
            2,
        )

        self.mock_historical_metadata.assert_not_called()
        self.mock_normal_metadata.assert_called_once()

    def test_partial_event_write_recovers_without_duplicates(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_historical_metadata.return_value = [
            self.chapter_two,
        ]

        real_add_event = database.add_event

        def partially_fail(**kwargs):
            if kwargs["event_type"] == "chapter_published":
                raise RuntimeError(
                    "Simulated chapter event failure"
                )

            return real_add_event(**kwargs)

        with patch(
            "discovery.add_event",
            side_effect=partially_fail,
        ):
            first = self.collect()

        self.assertEqual(first["saved"], 1)
        self.assertEqual(first["failed"], 0)
        self.assertEqual(first["events_created"], 1)
        self.assertTrue(self.is_pending())

        second = self.collect()

        self.assertEqual(second["saved"], 1)
        self.assertEqual(second["events_created"], 1)
        self.assertFalse(self.is_pending())

        self.assertEqual(
            len(database.get_events_for_work(
                self.work_id
            )),
            2,
        )


if __name__ == "__main__":
    unittest.main()