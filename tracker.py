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
FLAT_FEED_WINDOW = timedelta(hours=2)
MAX_SNAPSHOT_GAP = timedelta(minutes=45)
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


def is_regular_open(local, schedule):
    terms, exclusions = schedule
    today = local.date()
    if any(start <= today <= end for start, end in exclusions):
        return False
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
                return True
    return False


def chart_snapshots(rows):
    snapshots = defaultdict(list)
    for row in rows:
        fetched_at = datetime.fromisoformat(row["fetched_at_utc"])
        snapshots[fetched_at].append(row)

    streak = []
    previous_counts = None
    for fetched_at, snapshot in sorted(snapshots.items()):
        counts = sorted((row["area"], int(row["headcount"]), int(row["capacity"])) for row in snapshot)
        if streak and (counts != previous_counts or fetched_at - streak[-1][0] > MAX_SNAPSHOT_GAP):
            yield from keep_fresh_readings(streak)
            streak = []
        streak.append((fetched_at, snapshot))
        previous_counts = counts
    if streak:
        yield from keep_fresh_readings(streak)


def keep_fresh_readings(streak):
    if streak[-1][0] - streak[0][0] >= FLAT_FEED_WINDOW:
        yield streak[0]
    else:
        yield from streak


def summarize(rows, schedule):
    return summarize_snapshots(chart_snapshots(rows), schedule)


def summarize_snapshots(snapshots, schedule):
    by_date_hour = defaultdict(list)
    dates_by_week = defaultdict(set)
    for fetched_at, snapshot in snapshots:
        local = fetched_at.astimezone(TORONTO)
        if not is_regular_open(local, schedule):
            continue
        day = local.date()
        for row in snapshot:
            fraction = int(row["headcount"]) / int(row["capacity"])
            by_date_hour[row["area"], day, local.hour].append(fraction)
        dates_by_week[day - timedelta(days=day.weekday())].add(day)

    cells = defaultdict(list)
    for (area, day, hour), fractions in by_date_hour.items():
        cells[area, day.weekday(), hour].append(median(fractions))
    complete_weeks = sum(len(days) == 7 for days in dates_by_week.values())
    return cells, complete_weeks


def render(area, cells, complete_weeks, collection_status="No snapshots collected yet"):
    shades = ("#e3f4f0", "#b9e4db", "#78c8b7", "#287f71", "#154940")
    title = area.removeprefix("PAC - ")
    heading = f"{title} occupancy"
    if complete_weeks < 4:
        status = f"Preliminary · {complete_weeks} of 4 full weeks observed"
    else:
        status = f"{complete_weeks} full weeks observed"
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="720" height="796" viewBox="0 0 720 796"'
        ' role="img" aria-labelledby="title description">',
        f'<title id="title">{escape(heading)}</title>',
        '<desc id="description">Weekly heatmap of median percent full by local hour. '
        'Each value includes its number of observed dates. Blank cells have no eligible observations.</desc>',
        '<rect width="720" height="774" rx="16" fill="#f8fafc"/>',
        '<g font-family="system-ui, sans-serif" fill="#17252d">',
        f'<text x="24" y="35" font-size="23" font-weight="700">{escape(heading)}</text>',
        f'<text x="24" y="59" font-size="13">{status} · Waterloo local time</text>',
    ]
    for day, name in enumerate(calendar.day_abbr):
        parts.append(f'<text x="{124 + day * 88}" y="88" font-size="13" '
                     f'font-weight="650" text-anchor="middle">{name}</text>')
    for hour in range(24):
        y = 99 + hour * 26
        parts.append(f'<text x="66" y="{y + 16}" text-anchor="end" font-size="12">{hour:02d}:00</text>')
        for day in range(7):
            x = 82 + day * 88
            values = cells.get((area, day, hour), [])
            if not values:
                parts.append(f'<rect x="{x}" y="{y}" width="84" height="23" rx="4" fill="#e8edf1"/>')
                continue
            percent = round(median(values) * 100)
            level = min(int(median(values) * 5), 4)
            ink = "#ffffff" if level >= 3 else "#17252d"
            parts.append(
                f'<g><title>{calendar.day_abbr[day]} {hour:02d}:00 · {percent}% full · '
                f'{len(values)} dates</title><rect x="{x}" y="{y}" width="84" height="23" '
                f'rx="4" fill="{shades[level]}"/><text x="{x + 42}" y="{y + 15}" '
                f'text-anchor="middle" font-size="11" fill="{ink}">{percent}% · {len(values)}</text></g>'
            )
    parts.append('<text x="24" y="748" font-size="12">Median % full · number of dates | '
                 'Lighter teal means quieter. Gray means no eligible reading.</text>')
    parts.append(f'<text x="24" y="772" font-size="13">{escape(collection_status)}</text></g></svg>')
    return "\n".join(parts) + "\n"


def write_charts(rows, schedule, output_dir):
    rows = list(rows)
    eligible = list(chart_snapshots(rows))
    cells, weeks = summarize_snapshots(eligible, schedule)
    collection_status = "No snapshots collected yet"
    if eligible:
        latest = max(datetime.fromisoformat(row["fetched_at_utc"]) for row in rows)
        collection_status = f"Last snapshot {latest.astimezone(TORONTO):%Y-%m-%d %H:%M:%S %Z}"
        if latest > eligible[-1][0]:
            collection_status += " · Repeated counts excluded from heatmap"
    output_dir.mkdir(parents=True, exist_ok=True)
    for area, slug in AREAS.items():
        chart = render(area, cells, weeks, collection_status)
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
