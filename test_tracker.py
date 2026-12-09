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

    def test_collection_stays_off_until_enabled(self):
        with (
            patch.dict("os.environ", {"PAC_COLLECTION_ENABLED": "false"}),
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
                patch.dict("os.environ", {"PAC_COLLECTION_ENABLED": "true", "GITHUB_RUN_ID": "11"}),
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
                self.assertEqual(tracker.regular_opening_day(local, self.schedule) is not None, expected)

    def test_heatmap_weights_each_date_once(self):
        monday = datetime(2026, 11, 9, 18, tzinfo=tracker.TORONTO)
        rows = [row(monday), row(monday + timedelta(minutes=10)),
                row(monday + timedelta(minutes=30)), row(monday + timedelta(days=7), 100)]
        cells, weeks, estimates = tracker.summarize(rows, self.schedule)
        area = next(iter(tracker.AREAS))
        self.assertEqual(cells[area, 0, 18 * 60], [0, 1])
        self.assertEqual(weeks, 0)
        self.assertFalse(estimates)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            tracker.write_charts(rows, self.schedule, output)
            self.assertEqual(len(list(output.glob("*.svg"))), 5)
            chart = output / "free-weights.svg"
            ElementTree.parse(chart)
            self.assertIn("50% full · 2 dates", chart.read_text(encoding="utf-8"))

    def test_repeated_counts_fill_open_hours_and_skip_closed_hours(self):
        start = datetime(2026, 11, 30, 5, 30, tzinfo=tracker.TORONTO)
        snapshots = [
            row(start + timedelta(minutes=15 * index), 20, area)
            for index in range(10)
            for area in tracker.AREAS
        ]
        recovered_at = start + timedelta(minutes=150)
        snapshots += [row(recovered_at, 21 if index == 0 else 20, area)
                      for index, area in enumerate(tracker.AREAS)]
        cells, _, estimates = tracker.summarize(snapshots, self.schedule)
        free_weights = next(iter(tracker.AREAS))
        self.assertNotIn((free_weights, 0, 5 * 60 + 45), cells)
        self.assertEqual(cells[free_weights, 0, 6 * 60], [0.2])
        self.assertAlmostEqual(cells[free_weights, 0, 7 * 60][0], 0.205)
        self.assertEqual(estimates[free_weights, 0, 7 * 60], 1)
        self.assertEqual(cells[free_weights, 0, 8 * 60], [0.21])
        self.assertNotIn(("PAC - 2nd Floor - Cardio", 0, 7 * 60), estimates)

    def test_a_gap_with_no_open_slot_polls_stays_blank(self):
        monday = datetime(2026, 11, 30, 6, 45, tzinfo=tracker.TORONTO)
        snapshots = [row(monday + timedelta(minutes=offset), 20, area)
                     for offset in (0, 90) for area in tracker.AREAS]
        snapshots.extend(row(monday + timedelta(minutes=120), 21, area) for area in tracker.AREAS)
        snapshots.extend(row(monday + timedelta(minutes=150), 20, area) for area in tracker.AREAS)
        cells, _, estimates = tracker.summarize(snapshots, self.schedule)
        free_weights = next(iter(tracker.AREAS))
        self.assertEqual(cells[free_weights, 0, 6 * 60 + 45], [0.2])
        self.assertNotIn((free_weights, 0, 7 * 60), cells)
        self.assertEqual(cells[free_weights, 0, 8 * 60 + 15], [0.2])
        self.assertEqual(cells[free_weights, 0, 8 * 60 + 45], [0.21])
        self.assertEqual(cells[free_weights, 0, 9 * 60 + 15], [0.2])
        self.assertFalse(estimates)

    def test_charts_show_collection_through_flat_feed_and_recovery(self):
        start = datetime(2026, 11, 30, 6, tzinfo=tracker.TORONTO)
        snapshots = [row(start + timedelta(minutes=15 * index), 20, area)
                     for index in range(9) for area in tracker.AREAS]
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            chart = output / "free-weights.svg"
            tracker.write_charts(iter(snapshots), self.schedule, output)
            contents = chart.read_text(encoding="utf-8")
            self.assertIn("Last snapshot 2026-11-30 08:00:00 EST", contents)
            self.assertIn("Counts unchanged from previous poll", contents)
            self.assertIn("Mon 07:00 · 20% full", contents)

            recovered_at = start + timedelta(hours=2, minutes=15)
            snapshots.extend(row(recovered_at, 21, area) for area in tracker.AREAS)
            tracker.write_charts(iter(snapshots), self.schedule, output)
            contents = chart.read_text(encoding="utf-8")
            self.assertIn("Last snapshot 2026-11-30 08:15:00 EST", contents)
            self.assertIn("Mon 08:00 · 21% full · 1 date · 1 estimated", contents)
            self.assertNotIn("Counts unchanged from previous poll", contents)

    def test_linear_estimates_use_fifteen_minute_slots_and_keep_endpoints(self):
        start = datetime(2026, 11, 30, 9, 3, tzinfo=tracker.TORONTO)
        rows = [row(start + timedelta(minutes=15 * index), 50 if index < 8 else 100)
                for index in range(10)]
        cells, _, estimates = tracker.summarize(rows, self.schedule)
        area = next(iter(tracker.AREAS))
        for index in range(9):
            key = area, 0, 9 * 60 + 15 * index
            self.assertEqual(cells[key], [0.5 + index / 16])
            self.assertEqual(key in estimates, 0 < index < 8)
        self.assertEqual(cells[area, 0, 11 * 60 + 15], [1])
        self.assertNotIn((area, 0, 11 * 60 + 15), estimates)
        chart = tracker.render(area, cells, 0, estimates=estimates)
        self.assertIn("Mon 10:00 · 75% full · 1 date · 1 estimated", chart)
        self.assertIn('stroke-dasharray="1 2" pointer-events="none"', chart)

    def test_utc_capture_times_use_waterloo_day_and_quarter_hour(self):
        rows = [
            row(datetime(2026, 11, 30, 4, 15, tzinfo=timezone.utc), 20),
            row(datetime(2026, 11, 30, 5, 15, tzinfo=timezone.utc), 40),
            row(datetime(2026, 11, 30, 5, 45, tzinfo=timezone.utc), 60),
        ]
        cells, _, _ = tracker.summarize(rows, self.schedule)
        free_weights = next(iter(tracker.AREAS))
        self.assertEqual(dict(cells), {(free_weights, 6, 23 * 60 + 15): [0.2],
                                       (free_weights, 0, 15): [0.4]})

    def test_render_places_times_across_and_days_down(self):
        area = next(iter(tracker.AREAS))
        cells = {
            (area, 0, 600): [0.6],
            (area, 0, 615): [0.6, 0.6],
            (area, 1, 615): [0.6],
        }
        chart = ElementTree.fromstring(tracker.render(area, cells, 0, estimates={(area, 0, 615): 1}))
        ns = {"svg": "http://www.w3.org/2000/svg"}
        first, second, next_day = chart.findall(".//svg:g[svg:title]", ns)
        first_rect, second_rect, next_day_rect = (
            group.find("svg:rect", ns) for group in (first, second, next_day)
        )
        self.assertLess(int(first_rect.get("x")), int(second_rect.get("x")))
        self.assertEqual(first_rect.get("y"), second_rect.get("y"))
        self.assertEqual(second_rect.get("x"), next_day_rect.get("x"))
        self.assertLess(int(second_rect.get("y")), int(next_day_rect.get("y")))
        self.assertEqual(second.find("svg:title", ns).text, "Mon 10:15 · 60% full · 2 dates · 1 estimated")
        self.assertIsNotNone(second.find("svg:path", ns))
        self.assertIsNone(first.find("svg:path", ns))

    def test_four_complete_weeks_remove_preliminary_label(self):
        start = datetime(2026, 11, 2, 12, tzinfo=tracker.TORONTO)
        rows = [row(start + timedelta(days=offset), offset % 2) for offset in range(28)]
        cells, weeks, _ = tracker.summarize(rows, self.schedule)
        self.assertEqual(weeks, 4)
        self.assertNotIn("Preliminary", tracker.render(next(iter(tracker.AREAS)), cells, weeks))


if __name__ == "__main__":
    unittest.main()
