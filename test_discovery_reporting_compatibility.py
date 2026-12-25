import tempfile
import unittest

from pathlib import Path
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

import database
import dashboard_data
import daily_summary


class DiscoveryReportingCompatibilityTests(
    unittest.TestCase
):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.db_path = (
            Path(self.temp_dir.name) / "test.db"
        )

        for module in (
            database,
            dashboard_data,
            daily_summary,
        ):
            patcher = patch.object(
                module,
                "DATABASE_NAME",
                self.db_path,
            )

            patcher.start()
            self.addCleanup(patcher.stop)

        database.initialize_database()

        self.now = datetime.now(timezone.utc)

    def register_pending_work(self):
        database.register_discovered_works([
            {
                "ao3_work_id": 456,
                "title": "Newly Discovered Work",
            },
        ])

        return database.get_work_by_ao3_id(456)[0]

    def add_existing_work_with_history(self):
        database.add_work(
            123,
            "Existing Work",
        )

        work_id = database.get_work_by_ao3_id(123)[0]

        database.save_snapshot(
            work_id,
            {
                "hits": 100,
                "kudos": 10,
                "comments": 2,
                "public_bookmarks": 3,
            },
            source="ao3_public",
            collected_at=(
                self.now - timedelta(hours=25)
            ),
        )

        database.save_snapshot(
            work_id,
            {
                "hits": 115,
                "kudos": 12,
                "comments": 3,
                "public_bookmarks": 4,
            },
            source="ao3_public",
            collected_at=self.now,
        )

        return work_id

    def test_empty_database_has_stable_comparison_columns(self):
        changes = dashboard_data.get_period_changes(24)

        self.assertTrue(changes.empty)

        self.assertIn(
            "baseline_collected_at",
            changes.columns,
        )

        self.assertIn(
            "hits_change",
            changes.columns,
        )

        summary = daily_summary.build_daily_summary()

        self.assertIn(
            "No tracked works were found.",
            summary,
        )

    def test_pending_work_included_in_reporting(self):
        work_id = self.register_pending_work()

        overview = dashboard_data.get_overview_data()

        self.assertEqual(len(overview), 1)
        self.assertEqual(
            overview.iloc[0]["work_id"],
            work_id,
        )

        self.assertTrue(
            pd.isna(overview.iloc[0]["hits"])
        )

        self.assertTrue(
            pd.isna(overview.iloc[0]["collected_at"])
        )

        changes = dashboard_data.get_period_changes(24)

        self.assertEqual(len(changes), 1)

        row = changes.iloc[0]

        self.assertTrue(
            pd.isna(row["current_collected_at"])
        )

        self.assertTrue(
            pd.isna(row["baseline_collected_at"])
        )

        self.assertTrue(
            pd.isna(row["hits_change"])
        )

    def test_summary_with_registered_work_and_no_snapshots(self):
        self.register_pending_work()

        summary = daily_summary.build_daily_summary()

        self.assertIn(
            "Newly Discovered Work",
            summary,
        )

        self.assertIn(
            "No statistics collected yet.",
            summary,
        )

        self.assertIn(
            "0 of 1 works.",
            summary,
        )

        self.assertNotIn(
            "No tracked works were found.",
            summary,
        )

    def test_uncollected_work_prevents_full_portfolio_coverage(self):
        self.add_existing_work_with_history()
        self.register_pending_work()

        changes = dashboard_data.get_period_changes(24)

        self.assertEqual(len(changes), 2)

        available = (
            changes["baseline_collected_at"]
            .notna()
            .sum()
        )

        self.assertEqual(available, 1)

        existing = changes[
            changes["title"] == "Existing Work"
        ].iloc[0]

        self.assertEqual(existing["hits_change"], 15)
        self.assertEqual(existing["kudos_change"], 2)
        self.assertEqual(existing["baseline_hours"], 25)

        summary = daily_summary.build_daily_summary()

        self.assertIn(
            "Portfolio totals unavailable.",
            summary,
        )

        self.assertIn(
            "1 of 2 works.",
            summary,
        )

        self.assertIn(
            "Hits: +15",
            summary,
        )

        self.assertNotIn(
            "Hits gained:",
            summary,
        )

    def test_first_snapshot_without_baseline(self):
        work_id = self.register_pending_work()

        database.save_snapshot(
            work_id,
            {"hits": 10},
            source="ao3_public",
            collected_at=self.now,
        )

        summary = daily_summary.build_daily_summary()

        self.assertIn(
            "No 24-hour baseline yet.",
            summary,
        )

        self.assertNotIn(
            "No statistics collected yet.",
            summary,
        )

    def test_existing_full_coverage_preserved(self):
        self.add_existing_work_with_history()

        summary = daily_summary.build_daily_summary()

        self.assertIn(
            "Hits gained: +15",
            summary,
        )

        self.assertIn(
            "Kudos gained: +2",
            summary,
        )

        self.assertIn(
            "Actual comparison window: 25.0 hours",
            summary,
        )

        self.assertNotIn(
            "Portfolio totals unavailable.",
            summary,
        )

    def test_pending_work_presentation(self):
        self.register_pending_work()

        presentation = (
            dashboard_data.prepare_overview_presentation(
                dashboard_data.get_overview_data()
            )
        )

        self.assertEqual(
            presentation["observed_count"],
            0,
        )

        self.assertTrue(
            pd.isna(
                presentation["totals"]["hits"]
            )
        )

        self.assertTrue(
            presentation["hits_chart"].empty
        )

        row = presentation["table"].iloc[0]

        self.assertEqual(row["Chapters"], "—")

        self.assertEqual(
            row["Statistics"],
            "Awaiting statistics",
        )

    def test_existing_work_totals_with_pending_work(self):
        self.add_existing_work_with_history()
        self.register_pending_work()

        presentation = (
            dashboard_data.prepare_overview_presentation(
                dashboard_data.get_overview_data()
            )
        )

        self.assertEqual(
            presentation["observed_count"],
            1,
        )

        self.assertEqual(
            presentation["totals"]["hits"],
            115,
        )

        self.assertEqual(
            len(presentation["table"]),
            2,
        )

        self.assertEqual(
            len(presentation["hits_chart"]),
            1,
        )

        self.assertEqual(
            presentation["hits_chart"].iloc[0]["title"],
            "Existing Work",
        )

    def test_genuine_zero_preserved(self):
        database.add_work(
            123,
            "Genuine Zero Hits",
        )

        work_id = database.get_work_by_ao3_id(123)[0]

        database.save_snapshot(
            work_id,
            {
                "hits": 0,
                "kudos": 0,
                "comments": 0,
                "public_bookmarks": 0,
                "chapters_published": 2,
                "chapters_total": None,
            },
            source="ao3_public",
            collected_at=self.now,
        )

        self.register_pending_work()

        presentation = (
            dashboard_data.prepare_overview_presentation(
                dashboard_data.get_overview_data()
            )
        )

        self.assertEqual(
            presentation["totals"]["hits"],
            0,
        )

        self.assertEqual(
            len(presentation["hits_chart"]),
            1,
        )

        self.assertEqual(
            presentation["hits_chart"].iloc[0]["hits"],
            0,
        )

        table = presentation["table"]

        observed = table[
            table["Work"] == "Genuine Zero Hits"
        ].iloc[0]

        self.assertEqual(observed["Chapters"], "2/?")
        self.assertEqual(observed["Statistics"], "Available")

    def test_empty_dashboard_presentation(self):
        presentation = (
            dashboard_data.prepare_overview_presentation(
                dashboard_data.get_overview_data()
            )
        )

        self.assertEqual(
            presentation["observed_count"],
            0,
        )

        self.assertTrue(
            presentation["table"].empty
        )

        self.assertTrue(
            presentation["hits_chart"].empty
        )

        self.assertTrue(
            pd.isna(
                presentation["totals"]["hits"]
            )
        )

if __name__ == "__main__":
    unittest.main()