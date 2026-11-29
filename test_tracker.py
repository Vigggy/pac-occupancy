import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from xml.etree import ElementTree

import tracker


def fixture():
    cards = ['<span id="last-update">10:49 PM</span>']
    for index, area in enumerate(tracker.AREAS):
        canvas = (f'<canvas class="occupancy-chart" data-occupancy="{index}" '
                  f'data-remaining="{75 - index}"></canvas>')
        cards.append(f'<div class="occupancy-card"><h2><strong>{area}</strong></h2>'
                     f'{canvas}{canvas}</div>')
    return "\n".join(cards)


def row(local, headcount=0, area=None):
    return {
        "fetched_at_utc": local.astimezone(timezone.utc).isoformat(),
        "area": area or next(iter(tracker.AREAS)),
        "headcount": headcount,
        "capacity": 100,
    }


class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.schedule = tracker.load_schedule(tracker.ROOT / "calendar.json")

    def test_parse_five_areas_with_duplicate_canvases_and_a_zero(self):
        counts, source_time = tracker.parse_page(fixture())
        self.assertEqual(len(counts), 5)
        self.assertEqual(counts[next(iter(tracker.AREAS))], (0, 75))
        self.assertEqual(source_time, "10:49 PM")

    def test_requires_all_five_areas(self):
        with self.assertRaisesRegex(ValueError, "Missing PAC areas"):
            tracker.parse_page(fixture().replace("Warrior Zone", "Other area"))

    def test_conflicting_canvases_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "Conflicting occupancy"):
            tracker.parse_page(fixture().replace('data-occupancy="0"', 'data-occupancy="1"', 1))

    def test_snapshot_files_use_local_month_and_retries_are_idempotent(self):
        counts, source_time = tracker.parse_page(fixture())
        before_midnight = datetime(2026, 12, 1, 4, 55, tzinfo=timezone.utc)
        after_midnight = before_midnight + timedelta(minutes=15)
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)
            self.assertTrue(tracker.save_snapshot(data, "10", before_midnight, counts, source_time))
            self.assertFalse(tracker.save_snapshot(data, "10", after_midnight, counts, source_time))
            self.assertTrue(tracker.save_snapshot(data, "11", after_midnight, counts, source_time))
            self.assertEqual(sorted(p.name for p in data.iterdir()), ["2026-11.csv", "2026-12.csv"])
            self.assertEqual(len(list(tracker.read_rows(data))), 10)

    def test_collection_is_blocked_without_approval(self):
        with (
            patch.dict("os.environ", {"PAC_COLLECTION_APPROVED": "false"}),
            patch("sys.argv", ["tracker.py", "collect"]),
            patch.object(tracker, "fetch_page") as fetch,
            patch("sys.stderr"),
            self.assertRaises(SystemExit),
        ):
            tracker.main()
        fetch.assert_not_called()

    def test_network_or_parse_failure_keeps_previous_observations(self):
        counts, source_time = tracker.parse_page(fixture())
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "calendar.json").write_bytes((tracker.ROOT / "calendar.json").read_bytes())
            data = root / "data"
            tracker.save_snapshot(data, "10", datetime(2026, 11, 24, 12, tzinfo=timezone.utc),
                                  counts, source_time)
            path = data / "2026-11.csv"
            original = path.read_bytes()
            with (
                patch.object(tracker, "ROOT", root),
                patch("sys.argv", ["tracker.py", "collect"]),
                patch.dict("os.environ", {"PAC_COLLECTION_APPROVED": "true", "GITHUB_RUN_ID": "11"}),
                patch.object(tracker, "fetch_page", side_effect=[URLError("offline"), "<html></html>"]),
            ):
                for expected_error in (URLError, ValueError):
                    with self.assertRaises(expected_error):
                        tracker.main()
            self.assertEqual(path.read_bytes(), original)
            self.assertFalse((root / "charts").exists())

    def test_hours_dst_reading_week_and_exam_period(self):
        for utc_time, expected in [
            ("2026-11-01T04:29:00+00:00", True),  # 00:29 before Toronto's fall-back.
            ("2026-11-01T04:30:00+00:00", False),
            ("2026-11-01T05:10:00+00:00", False),  # First occurrence of 01:10.
            ("2026-11-01T06:10:00+00:00", False),  # Second occurrence of 01:10.
            ("2026-11-01T14:00:00+00:00", True),  # Sunday opens at 09:00 EST.
            ("2026-10-12T17:00:00+00:00", False),
            ("2026-12-10T17:00:00+00:00", False),
        ]:
            with self.subTest(utc_time=utc_time):
                local = datetime.fromisoformat(utc_time).astimezone(tracker.TORONTO)
                self.assertEqual(tracker.is_regular_open(local, self.schedule), expected)

    def test_heatmap_weights_each_date_once(self):
        monday = datetime(2026, 11, 9, 18, tzinfo=tracker.TORONTO)
        rows = [row(monday), row(monday + timedelta(minutes=15)),
                row(monday + timedelta(minutes=30)), row(monday + timedelta(days=7), 100)]
        cells, weeks = tracker.summarize(rows, self.schedule)
        area = next(iter(tracker.AREAS))
        self.assertEqual(cells[area, 0, 18], [0, 1])
        self.assertEqual(weeks, 0)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            tracker.write_charts(rows, self.schedule, output)
            self.assertEqual(len(list(output.glob("*.svg"))), 5)
            chart = output / "free-weights.svg"
            ElementTree.parse(chart)
            self.assertIn("50% full · 2 dates", chart.read_text(encoding="utf-8"))

    def test_four_complete_weeks_remove_preliminary_label(self):
        start = datetime(2026, 11, 2, 12, tzinfo=tracker.TORONTO)
        rows = [row(start + timedelta(days=offset)) for offset in range(28)]
        cells, weeks = tracker.summarize(rows, self.schedule)
        self.assertEqual(weeks, 4)
        self.assertNotIn("Preliminary", tracker.render(next(iter(tracker.AREAS)), cells, weeks))


if __name__ == "__main__":
    unittest.main()
