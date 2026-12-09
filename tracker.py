"""Collect public aggregate PAC occupancy and render weekly heatmaps."""

import argparse
import calendar
import csv
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from statistics import median
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
TORONTO = ZoneInfo("America/Toronto")
SLOT_MINUTES = 15
SLOT_DURATION = timedelta(minutes=SLOT_MINUTES)
SOURCE = "https://warrior.uwaterloo.ca/FacilityOccupancy"
AREAS = {
    "PAC - 1st Floor - Free Weights": "free-weights",
    "PAC - 2nd Floor - Cardio": "cardio",
    "PAC - 2nd Floor - Weight Machines": "weight-machines",
    "PAC - 1st Floor - Functional": "functional",
    "Warrior Zone": "warrior-zone",
}
FIELDS = ("run_id", "fetched_at_utc", "source_time_local", "area", "headcount", "capacity")


class OccupancyPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.area = ""
        self.capture_title = False
        self.capture_time = False
        self.source_time = ""
        self.counts = {}

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        classes = (attrs.get("class") or "").split()
        if tag == "div" and "occupancy-card" in classes:
            self.area = ""
        if tag == "h2":
            self.capture_title = True
            self.area = ""
        if tag == "span" and attrs.get("id") == "last-update":
            self.capture_time = True
        if tag == "canvas" and self.area in AREAS and "occupancy-chart" in classes:
            count = int(attrs["data-occupancy"])
            capacity = count + int(attrs["data-remaining"])
            if count < 0 or capacity <= 0:
                raise ValueError(f"Invalid occupancy for {self.area}")
            if self.counts.setdefault(self.area, (count, capacity)) != (count, capacity):
                raise ValueError(f"Conflicting occupancy for {self.area}")

    def handle_endtag(self, tag):
        if tag == "h2":
            self.capture_title = False
            self.area = self.area.strip()
        if tag == "span":
            self.capture_time = False

    def handle_data(self, data):
        if self.capture_title:
            self.area += data
        if self.capture_time:
            self.source_time += data


def parse_page(html):
    page = OccupancyPage()
    page.feed(html)
    page.close()
    missing = AREAS.keys() - page.counts.keys()
    if missing:
        raise ValueError(f"Missing PAC areas: {', '.join(sorted(missing))}")
    source_time = page.source_time.strip()
    if not re.fullmatch(r"(?:0?[1-9]|1[0-2]):[0-5][0-9] [AP]M", source_time):
        source_time = ""
    return page.counts, source_time


def fetch_page():
    request = Request(SOURCE, headers={"User-Agent": "PAC-Occupancy-Tracker/1.0"})
    with urlopen(request, timeout=20) as response:
        if response.geturl() != SOURCE:
            raise ValueError("Occupancy request redirected")
        return response.read().decode(response.headers.get_content_charset() or "utf-8")


def read_rows(data_dir):
    for path in sorted(data_dir.glob("????-??.csv")):
        with path.open(newline="", encoding="utf-8") as stream:
            yield from csv.DictReader(stream)


def save_snapshot(data_dir, run_id, fetched_at, counts, source_time):
    if any(row["run_id"] == run_id for row in read_rows(data_dir)):
        return False
    month = fetched_at.astimezone(TORONTO).strftime("%Y-%m")
    path = data_dir / f"{month}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    try:
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        with temporary.open("w", newline="", encoding="utf-8") as stream:
            stream.write(existing)
            writer = csv.writer(stream, lineterminator="\n")
            if not existing:
                writer.writerow(FIELDS)
            for area in AREAS:
                writer.writerow((run_id, fetched_at.isoformat(), source_time, area, *counts[area]))
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def load_schedule(path):
    config = json.loads(path.read_text(encoding="utf-8"))
    return (
        [
            (
                date.fromisoformat(term["start"]),
                date.fromisoformat(term["end"]),
                time.fromisoformat(term["weekday_open"]),
                time.fromisoformat(term["weekend_open"]),
                time.fromisoformat(term["close"]),
            )
            for term in config["terms"]
        ],
        [(date.fromisoformat(start), date.fromisoformat(end)) for start, end in config["excluded"]],
    )


def regular_opening_day(local, schedule):
    terms, exclusions = schedule
    today = local.date()
    if any(start <= today <= end for start, end in exclusions):
        return None
    for opening_day in (today, today - timedelta(days=1)):
        if any(start <= opening_day <= end for start, end in exclusions):
            continue
        for start, end, weekday_open, weekend_open, close_at in terms:
            if not start <= opening_day <= end:
                continue
            open_at = weekday_open if opening_day.weekday() < 5 else weekend_open
            closing_day = opening_day + timedelta(days=int(close_at <= open_at))
            opens = datetime.combine(opening_day, open_at, TORONTO)
            closes = datetime.combine(closing_day, close_at, TORONTO)
            if opens <= local < closes:
                return opening_day
    return None


def group_snapshots(rows):
    snapshots = defaultdict(list)
    for row in rows:
        fetched_at = datetime.fromisoformat(row["fetched_at_utc"])
        snapshots[fetched_at].append(row)

    return sorted(snapshots.items())


def summarize(rows, schedule):
    return summarize_snapshots(group_snapshots(rows), schedule)


def interpolate_slots(values_by_slot):
    """Estimate repeated interior slots between different reported values."""
    plateau = []
    for slot, value in sorted(values_by_slot.items()):
        if plateau and slot - plateau[-1][0] != SLOT_DURATION:
            yield from ((time_slot, observed, False) for time_slot, observed in plateau)
            plateau.clear()
        if plateau and value != plateau[0][1]:
            start, initial = plateau[0]
            yield start, initial, False
            for repeated_slot, _ in plateau[1:]:
                progress = (repeated_slot - start) / (slot - start)
                yield repeated_slot, initial + (value - initial) * progress, True
            plateau.clear()
        plateau.append((slot, value))
    yield from ((time_slot, observed, False) for time_slot, observed in plateau)


def summarize_snapshots(snapshots, schedule):
    by_session = defaultdict(lambda: defaultdict(list))
    dates_by_week = defaultdict(set)
    for fetched_at, snapshot in snapshots:
        local = fetched_at.astimezone(TORONTO)
        opening_day = regular_opening_day(local, schedule)
        if opening_day is None:
            continue
        day = local.date()
        slot = local.replace(minute=local.minute // SLOT_MINUTES * SLOT_MINUTES,
                             second=0, microsecond=0).astimezone(timezone.utc)
        for row in snapshot:
            fraction = int(row["headcount"]) / int(row["capacity"])
            by_session[row["area"], opening_day][slot].append(fraction)
        dates_by_week[day - timedelta(days=day.weekday())].add(day)

    cells = defaultdict(list)
    estimated_dates = defaultdict(int)
    for (area, _), readings in by_session.items():
        observations = {slot: median(values) for slot, values in readings.items()}
        for slot, fraction, estimated in interpolate_slots(observations):
            local = slot.astimezone(TORONTO)
            key = area, local.weekday(), local.hour * 60 + local.minute
            cells[key].append(fraction)
            if estimated:
                estimated_dates[key] += 1
    complete_weeks = sum(len(days) == 7 for days in dates_by_week.values())
    return cells, complete_weeks, estimated_dates


def render(area, cells, complete_weeks, collection_status="No snapshots collected yet", *, estimates=None):
    if estimates is None:
        estimates = {}
    shades = ("#e3f4f0", "#b9e4db", "#78c8b7", "#287f71", "#154940")
    title = area.removeprefix("PAC - ")
    heading = f"{title} occupancy"
    if complete_weeks < 4:
        status = f"Preliminary · {complete_weeks} of 4 full weeks observed"
    else:
        status = f"{complete_weeks} full weeks observed"
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="720" height="1890" viewBox="0 0 720 1890"'
        ' role="img" aria-labelledby="title description">',
        f'<title id="title">{escape(heading)}</title>',
        '<desc id="description">Weekly heatmap of median percent full in 15-minute local time slots. '
        'Dashed cells include estimates. Each value includes its number of sampled dates.</desc>',
        '<rect width="720" height="1890" rx="16" fill="#f8fafc"/>',
        '<g font-family="system-ui, sans-serif" fill="#17252d">',
        f'<text x="24" y="35" font-size="23" font-weight="700">{escape(heading)}</text>',
        f'<text x="24" y="59" font-size="13">{status} · Waterloo local time</text>',
    ]
    for day, name in enumerate(calendar.day_abbr):
        parts.append(f'<text x="{124 + day * 88}" y="88" font-size="13" '
                     f'font-weight="650" text-anchor="middle">{name}</text>')
    previous_percent = [None] * 7
    for minute in range(0, 24 * 60, SLOT_MINUTES):
        y = 99 + minute // SLOT_MINUTES * 18
        hour, quarter = divmod(minute, 60)
        clock = f"{hour:02d}:{quarter:02d}"
        weight = "650" if quarter == 0 else "400"
        parts.append(f'<text x="66" y="{y + 11}" text-anchor="end" font-size="10" '
                     f'font-weight="{weight}">{clock}</text>')
        for day in range(7):
            x = 82 + day * 88
            key = area, day, minute
            values = cells.get(key, [])
            if not values:
                previous_percent[day] = None
                parts.append(f'<rect x="{x}" y="{y}" width="84" height="15" rx="3" fill="#e8edf1"/>')
                continue
            fraction = median(values)
            percent = round(fraction * 100)
            level = min(int(fraction * 5), 4)
            dates = "date" if len(values) == 1 else "dates"
            estimated = estimates.get(key, 0)
            ink = "#ffffff" if level >= 3 else "#17252d"
            outline = f' stroke="{ink}" stroke-dasharray="3 2"' if estimated else ""
            details = f" · {estimated} estimated" if estimated else ""
            label = ""
            if percent != previous_percent[day]:
                label = (
                    f'<text x="{x + 42}" y="{y + 11}" text-anchor="middle" '
                    f'font-size="10" fill="{ink}">{percent}%</text>'
                )
            parts.append(
                f'<g><title>{calendar.day_abbr[day]} {clock} · {percent}% full · '
                f'{len(values)} {dates}{details}</title><rect x="{x}" y="{y}" width="84" height="15" '
                f'rx="3" fill="{shades[level]}"{outline}/>{label}</g>'
            )
            previous_percent[day] = percent
    parts.append('<text x="24" y="1844" font-size="12">Lighter teal means quieter. '
                 'Dashed cells include estimates. Gray means closed or no poll.</text>')
    parts.append(f'<text x="24" y="1867" font-size="13">{escape(collection_status)}</text></g></svg>')
    return "\n".join(parts) + "\n"


def write_charts(rows, schedule, output_dir):
    snapshots = group_snapshots(rows)
    cells, weeks, estimates = summarize_snapshots(snapshots, schedule)
    collection_status = "No snapshots collected yet"
    if snapshots:
        latest, _ = snapshots[-1]
        collection_status = f"Last snapshot {latest.astimezone(TORONTO):%Y-%m-%d %H:%M:%S %Z}"
        if len(snapshots) > 1:
            reported = [
                {row["area"]: (row["headcount"], row["capacity"]) for row in snapshot}
                for _, snapshot in snapshots[-2:]
            ]
            if reported[0] == reported[1]:
                collection_status += " · Counts unchanged from previous poll"
    output_dir.mkdir(parents=True, exist_ok=True)
    for area, slug in AREAS.items():
        chart = render(area, cells, weeks, collection_status, estimates=estimates)
        (output_dir / f"{slug}.svg").write_text(chart, encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("collect", "charts"))
    args = parser.parse_args()
    data_dir = ROOT / "data"
    schedule = load_schedule(ROOT / "calendar.json")
    if args.command == "collect":
        if os.getenv("PAC_COLLECTION_ENABLED") != "true":
            parser.error("Live collection requires PAC_COLLECTION_ENABLED=true.")
        run_id = os.environ["GITHUB_RUN_ID"]
        if any(row["run_id"] == run_id for row in read_rows(data_dir)):
            print(f"Run {run_id} was already recorded.")
        else:
            counts, source_time = parse_page(fetch_page())
            fetched_at = datetime.now(timezone.utc)
            save_snapshot(data_dir, run_id, fetched_at, counts, source_time)
            print(f"Recorded {len(counts)} areas for run {run_id}.")
    write_charts(read_rows(data_dir), schedule, ROOT / "charts")


if __name__ == "__main__":
    main()
