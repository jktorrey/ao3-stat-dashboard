import unittest
import tempfile

from pathlib import Path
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

        self.mock_listing = self.start_patch(
            "discovery.fetch_user_works"
        )

        self.mock_listing.return_value = [
            self.work
        ]

        self.mock_stats = self.start_patch(
            "discovery.fetch_work_stats"
        )

        self.mock_stats.return_value = (
            self.stats
        )

        self.mock_chapters = self.start_patch(
            "discovery.fetch_chapter_metadata"
        )

        self.mock_chapters.return_value = []

    def start_patch(self, target):
        patcher = patch(target)
        mocked = patcher.start()

        self.addCleanup(patcher.stop)

        return mocked

    def assert_work_not_registered(self):
        self.assertIsNone(
            database.get_work_by_ao3_id(123)
        )

        self.assertEqual(
            len(database.get_all_works()),
            0,
        )

    def test_actual_work_registration(self):
        result = discovery.discover_and_add_new_works()

        self.assertEqual(
            result["status"], "success"
        )

        self.assertEqual(result["added"], 1)

        saved_work = database.get_work_by_ao3_id(
            123
        )

        self.assertIsNotNone(saved_work)
        self.assertEqual(saved_work[2], "Test Work")

        self.mock_stats.assert_called_once_with(
            self.work["url"],
            max_attempts=1,
        )

    def test_initial_snapshot_created(self):
        discovery.discover_and_add_new_works()

        saved_work = database.get_work_by_ao3_id(
            123
        )

        snapshots = database.get_snapshots_for_work(
            saved_work[0]
        )

        self.assertEqual(len(snapshots), 1)

        snapshot = snapshots[0]

        self.assertEqual(snapshot[1], 100)
        self.assertEqual(snapshot[2], 10)
        self.assertEqual(snapshot[3], 2)
        self.assertEqual(snapshot[4], 3)
        self.assertEqual(snapshot[5], 2000)
        self.assertEqual(snapshot[11], "ao3_public")

    def test_publication_event_created(self):
        discovery.discover_and_add_new_works()

        saved_work = database.get_work_by_ao3_id(
            123
        )

        self.assertTrue(
            database.event_type_exists(
                saved_work[0],
                "work_published",
            )
        )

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

        saved_work = database.get_work_by_ao3_id(
            123
        )

        snapshots = database.get_snapshots_for_work(
            saved_work[0]
        )

        self.assertEqual(len(snapshots), 1)

        self.mock_stats.assert_called_once()

    def test_initial_stats_429(self):
        self.mock_stats.side_effect = AO3HTTPError(
            status_code=429,
            url=self.work["url"],
            retry_after=7200,
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(
            result["status"], "partial"
        )

        self.assertIn("HTTP 429", result["error"])

        self.assert_work_not_registered()

        self.mock_chapters.assert_not_called()

    def test_initial_stats_404(self):
        self.mock_stats.side_effect = AO3HTTPError(
            status_code=404,
            url=self.work["url"],
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(
            result["status"], "partial"
        )

        self.assertIn("HTTP 404", result["error"])

        self.assert_work_not_registered()

    def test_chapter_metadata_429(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_chapters.side_effect = AO3HTTPError(
            status_code=429,
            url=self.work["url"],
            retry_after=3600,
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(
            result["status"], "partial"
        )

        self.assertIn("HTTP 429", result["error"])

        self.assert_work_not_registered()

        self.mock_chapters.assert_called_once_with(
            self.work["url"],
            max_attempts=1,
        )

    def test_chapter_metadata_503(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_chapters.side_effect = AO3HTTPError(
            status_code=503,
            url=self.work["url"],
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(
            result["status"], "partial"
        )

        self.assertIn("HTTP 503", result["error"])

        self.assert_work_not_registered()

    def test_optional_chapter_metadata_failure(self):
        self.stats["chapters_published"] = 2
        self.stats["chapters_total"] = 3

        self.mock_chapters.side_effect = AO3HTTPError(
            status_code=404,
            url=self.work["url"],
        )

        result = discovery.discover_and_add_new_works()

        self.assertEqual(
            result["status"], "success"
        )

        self.assertEqual(result["added"], 1)

        self.assertIsNotNone(
            database.get_work_by_ao3_id(123)
        )


if __name__ == "__main__":
    unittest.main()