import unittest
import tempfile

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import database
import discovery

from collector import AO3HTTPError


class DiscoveryInitializationTests(unittest.TestCase):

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

        self.mock_listing = self.start_patch(
            "discovery.fetch_user_works"
        )

        self.mock_listing.return_value = [self.work]

        self.mock_stats = self.start_patch(
            "collector.fetch_ao3_page"
        )

        self.mock_chapters = self.start_patch(
            "discovery.fetch_chapter_metadata"
        )

    def start_patch(self, target):
        patcher = patch(target)
        mocked = patcher.start()

        self.addCleanup(patcher.stop)

        return mocked

    def get_registered_work_id(self):
        saved = database.get_work_by_ao3_id(123)

        self.assertIsNotNone(saved)

        return saved[0]

    def test_actual_work_registration(self):
        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["added"], 1)

        saved = database.get_work_by_ao3_id(123)

        self.assertIsNotNone(saved)
        self.assertEqual(saved[2], "Test Work")
        self.assertEqual(saved[3], self.work["url"])

        self.assertTrue(
            database.is_discovery_backfill_pending(
                saved[0]
            )
        )

    def test_initial_snapshot_deferred(self):
        discovery.discover_and_add_new_works()

        work_id = self.get_registered_work_id()

        self.assertEqual(
            database.get_snapshots_for_work(work_id),
            [],
        )

        self.mock_stats.assert_not_called()

    def test_publication_event_deferred(self):
        discovery.discover_and_add_new_works()

        work_id = self.get_registered_work_id()

        self.assertEqual(
            database.get_events_for_work(work_id),
            [],
        )

        self.assertTrue(
            database.is_discovery_backfill_pending(
                work_id
            )
        )

        self.mock_chapters.assert_not_called()

    def test_repeated_discovery_no_duplicates(self):
        first = discovery.discover_and_add_new_works()
        second = discovery.discover_and_add_new_works()

        self.assertEqual(first["added"], 1)
        self.assertEqual(second["added"], 0)
        self.assertEqual(second["new"], 0)

        self.assertEqual(
            len(database.get_all_works()),
            1,
        )

        self.mock_stats.assert_not_called()
        self.mock_chapters.assert_not_called()

    def test_initial_stats_429_does_not_block_registration(self):
        self.mock_stats.side_effect = AO3HTTPError(
            status_code=429,
            url=self.work["url"],
            retry_after=7200,
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["added"], 1)

        self.get_registered_work_id()

        self.mock_stats.assert_not_called()

    def test_initial_stats_404_does_not_block_registration(self):
        self.mock_stats.side_effect = AO3HTTPError(
            status_code=404,
            url=self.work["url"],
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["added"], 1)

        self.get_registered_work_id()

        self.mock_stats.assert_not_called()

    def test_chapter_metadata_requests_deferred(self):
        self.mock_chapters.side_effect = AO3HTTPError(
            status_code=503,
            url=self.work["url"],
            retry_after=3600,
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["added"], 1)

        self.get_registered_work_id()

        self.mock_chapters.assert_not_called()

    def test_christmas_eve_discovery_regression(self):
        for ao3_id in range(101, 108):
            database.add_work(
                ao3_id,
                f"Existing Work {ao3_id}",
            )

        existing = [
            {
                "ao3_work_id": ao3_id,
                "title": f"Existing Work {ao3_id}",
                "url": (
                    "https://archiveofourown.org"
                    f"/works/{ao3_id}"
                ),
            }
            for ao3_id in range(101, 108)
        ]

        new_works = [
            {
                "ao3_work_id": 98117806,
                "title": "While You Were Hunting",
                "url": (
                    "https://archiveofourown.org"
                    "/works/98117806"
                ),
            },
            {
                "ao3_work_id": 96786496,
                "title": "Some Like It Room Temperature",
                "url": (
                    "https://archiveofourown.org"
                    "/works/96786496"
                ),
            },
        ]

        self.mock_listing.return_value = (
            new_works + existing
        )

        self.mock_stats.side_effect = AO3HTTPError(
            status_code=429,
            url=new_works[0]["url"],
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["found"], 9)
        self.assertEqual(result["new"], 2)
        self.assertEqual(result["added"], 2)
        self.assertEqual(result["failed"], 0)

        self.assertEqual(
            len(database.get_all_works()),
            9,
        )

        for work in new_works:
            saved = database.get_work_by_ao3_id(
                work["ao3_work_id"]
            )

            self.assertIsNotNone(saved)

            self.assertTrue(
                database.is_discovery_backfill_pending(
                    saved[0]
                )
            )

        self.mock_stats.assert_not_called()
        self.mock_chapters.assert_not_called()

    def test_successful_detection_resets_previous_failures(self):
        database.record_discovery_failure(
            error="Previous HTTP 429",
            retry_after=(
                datetime.now(timezone.utc)
                - timedelta(minutes=1)
            ),
        )

        result = discovery.discover_and_add_new_works()

        state = database.get_discovery_state()

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["added"], 1)

        self.assertEqual(
            state["discovery_failure_count"],
            0,
        )

        self.assertIsNone(
            state["discovery_retry_after"]
        )

        self.assertIsNotNone(
            state["last_successful_discovery"]
        )

        self.mock_stats.assert_not_called()
        self.mock_chapters.assert_not_called()


if __name__ == "__main__":
    unittest.main()