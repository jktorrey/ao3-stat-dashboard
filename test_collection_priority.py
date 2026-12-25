import tempfile
import unittest

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, call

import database
import collection

from collector import AO3HTTPError


class CollectionPriorityTests(unittest.TestCase):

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

        self.now = datetime.now(timezone.utc)

        self.stats = {
            "hits": 100,
            "kudos": 10,
            "comments": 2,
            "public_bookmarks": 3,
            "word_count": 2000,
            "chapters_published": 1,
            "chapters_total": 1,
        }

    def add_work(self, ao3_work_id, title):
        database.add_work(
            ao3_work_id,
            title,
        )

        return database.get_work_by_ao3_id(
            ao3_work_id
        )[0]

    def add_snapshot(
        self,
        work_id,
        age_hours,
        source="ao3_public",
    ):
        database.save_snapshot(
            work_id,
            self.stats,
            source=source,
            collected_at=(
                self.now
                - timedelta(hours=age_hours)
            ),
        )

    def priority_ids(self):
        return [
            work[1]
            for work in database.get_works_for_collection()
        ]

    def test_oldest_snapshot_prioritized_over_title(self):
        fresh_id = self.add_work(
            123,
            "A Fresh Work",
        )

        stale_id = self.add_work(
            456,
            "Z Stale Work",
        )

        self.add_snapshot(fresh_id, 2)
        self.add_snapshot(stale_id, 18)

        self.assertEqual(
            self.priority_ids(),
            [456, 123],
        )

        self.assertEqual(
            [
                work[1]
                for work in database.get_all_works()
            ],
            [123, 456],
        )

    def test_works_without_live_snapshots_first(self):
        live_id = self.add_work(
            123,
            "A Live Work",
        )

        manual_id = self.add_work(
            456,
            "B Manual Work",
        )

        imported_id = self.add_work(
            789,
            "C Imported Work",
        )

        self.add_work(
            999,
            "D New Work",
        )

        self.add_snapshot(live_id, 20)

        self.add_snapshot(
            manual_id,
            1,
            source="manual",
        )

        self.add_snapshot(
            imported_id,
            1,
            source="csv_import",
        )

        self.assertEqual(
            self.priority_ids(),
            [456, 789, 999, 123],
        )

    def test_manual_snapshot_does_not_improve_live_priority(self):
        stale_id = self.add_work(
            123,
            "Stale Live Work",
        )

        fresh_id = self.add_work(
            456,
            "Fresh Live Work",
        )

        self.add_snapshot(stale_id, 24)
        self.add_snapshot(fresh_id, 6)

        self.add_snapshot(
            stale_id,
            1,
            source="manual",
        )

        self.assertEqual(
            self.priority_ids(),
            [123, 456],
        )

    def test_priority_uses_latest_live_snapshot(self):
        first_id = self.add_work(
            123,
            "First Work",
        )

        second_id = self.add_work(
            456,
            "Second Work",
        )

        self.add_snapshot(first_id, 48)
        self.add_snapshot(second_id, 12)

        self.assertEqual(
            self.priority_ids(),
            [123, 456],
        )

        self.add_snapshot(first_id, 1)

        self.assertEqual(
            self.priority_ids(),
            [456, 123],
        )

    def test_equal_priorities_have_deterministic_order(self):
        first_id = self.add_work(
            300,
            "Same Title",
        )

        second_id = self.add_work(
            200,
            "same title",
        )

        third_id = self.add_work(
            400,
            "Another Work",
        )

        for work_id in (
            first_id,
            second_id,
            third_id,
        ):
            database.save_snapshot(
                work_id,
                self.stats,
                source="ao3_public",
                collected_at=self.now,
            )

        expected = [400, 200, 300]

        self.assertEqual(
            self.priority_ids(),
            expected,
        )

        self.assertEqual(
            self.priority_ids(),
            expected,
        )

    def test_timestamp_offsets_compared_chronologically(self):
        first_id = self.add_work(
            123,
            "First Work",
        )

        second_id = self.add_work(
            456,
            "Second Work",
        )

        database.save_snapshot(
            first_id,
            self.stats,
            source="ao3_public",
            collected_at=(
                "2026-12-25T08:00:00-05:00"
            ),
        )

        database.save_snapshot(
            second_id,
            self.stats,
            source="ao3_public",
            collected_at=(
                "2026-12-25T12:30:00+00:00"
            ),
        )

        self.assertEqual(
            self.priority_ids(),
            [456, 123],
        )

    def test_collection_cycle_priority_and_failure_recovery(self):
        stale_id = self.add_work(
            123,
            "Stale Work",
        )

        fresh_id = self.add_work(
            456,
            "Fresh Work",
        )

        new_id = self.add_work(
            789,
            "New Work",
        )

        self.add_snapshot(stale_id, 18)
        self.add_snapshot(fresh_id, 3)

        self.assertEqual(
            self.priority_ids(),
            [789, 123, 456],
        )

        with patch(
            "collection.fetch_work_stats",
            side_effect=[
                self.stats,
                AO3HTTPError(
                    status_code=429,
                    url=(
                        "https://archiveofourown.org"
                        "/works/123"
                    ),
                ),
                self.stats,
            ],
        ) as mock_fetch, patch(
            "collection.time.sleep"
        ) as mock_sleep:

            result = collection.collect_all_stats()

        self.assertEqual(result["saved"], 2)
        self.assertEqual(result["failed"], 1)

        self.assertEqual(
            mock_fetch.call_args_list,
            [
                call(
                    "https://archiveofourown.org/works/789"
                ),
                call(
                    "https://archiveofourown.org/works/123"
                ),
                call(
                    "https://archiveofourown.org/works/456"
                ),
            ],
        )

        self.assertEqual(
            mock_sleep.call_args_list,
            [
                call(collection.INTER_WORK_DELAY_SECONDS),
                call(collection.INTER_WORK_DELAY_SECONDS),
            ],
        )

        self.assertEqual(
            len(database.get_snapshots_for_work(
                new_id
            )),
            1,
        )

        self.assertEqual(
            len(database.get_snapshots_for_work(
                stale_id
            )),
            1,
        )

        self.assertEqual(
            len(database.get_snapshots_for_work(
                fresh_id
            )),
            2,
        )

        self.assertEqual(
            self.priority_ids()[0],
            123,
        )

    def test_empty_database(self):
        self.assertEqual(
            database.get_works_for_collection(),
            [],
        )

        with patch(
            "collection.fetch_work_stats"
        ) as mock_fetch, patch(
            "collection.time.sleep"
        ) as mock_sleep:

            result = collection.collect_all_stats()

        self.assertEqual(result["saved"], 0)
        self.assertEqual(result["failed"], 0)

        mock_fetch.assert_not_called()
        mock_sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()