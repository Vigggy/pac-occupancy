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
    shades = ("#dcecff", "#b1d2fc", "#73a9ed", "#3d73c2", "#244880")
    ranges = ("0–19%", "20–39%", "40–59%", "60–79%", "80%+")
    missing = "#e9eef5"
    title = area.removeprefix("PAC - ")
    heading = f"{title} occupancy"
    if complete_weeks < 4:
        status = f"Preliminary · {complete_weeks} of 4 full weeks observed"
    else:
        status = f"{complete_weeks} full weeks observed"

    plot_left, plot_top = 72, 118
    slot_width, day_height = 9, 33
    plot_width = 24 * 60 // SLOT_MINUTES * slot_width
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="960" height="418" viewBox="0 0 960 418"'
        ' role="img" aria-labelledby="title description">',
        f'<title id="title">{escape(heading)}</title>',
        '<desc id="description">Each row is a day of the week. Time runs left to right in 15-minute '
        'Waterloo time slots. Darker blue means busier. Dotted underlines mark estimates.</desc>',
        '<rect x="0.5" y="0.5" width="959" height="417" rx="16" fill="#ffffff" stroke="#dbe4ef"/>',
        '<g font-family="system-ui, -apple-system, sans-serif" fill="#17263e">',
        f'<text x="24" y="43" font-size="27" font-weight="700">{escape(heading)}</text>',
        f'<text x="24" y="67" font-size="13" fill="#52647d">Waterloo local time · 15-minute slots · {status}</text>',
        f'<rect x="{plot_left - 4}" y="{plot_top - 5}" width="{plot_width + 8}" height="234" '
        'rx="8" fill="#f5f8fc"/>',
    ]
    for hour in range(0, 25, 3):
        x = plot_left + hour * 60 // SLOT_MINUTES * slot_width
        anchor = {0: "start", 24: "end"}.get(hour, "middle")
        parts.append(f'<text x="{x}" y="103" font-size="11" font-weight="600" '
                     f'text-anchor="{anchor}" fill="#52647d">{hour:02d}:00</text>')
        if 0 < hour < 24:
            parts.append(f'<path d="M{x - 0.5} 110v235" stroke="#c8d5e6"/>')

    for day, name in enumerate(calendar.day_abbr):
        y = plot_top + day * day_height
        parts.append(f'<text x="24" y="{y + 17}" font-size="13" font-weight="650">{name}</text>')
        for minute in range(0, 24 * 60, SLOT_MINUTES):
            x = plot_left + minute // SLOT_MINUTES * slot_width
            key = area, day, minute
            values = cells.get(key, [])
            if not values:
                parts.append(f'<rect x="{x}" y="{y}" width="8" height="24" rx="2" fill="{missing}"/>')
                continue

            fraction = median(values)
            percent = round(fraction * 100)
            level = min(percent // 20, len(shades) - 1)
            dates = "date" if len(values) == 1 else "dates"
            estimated = estimates.get(key, 0)
            details = f" · {estimated} estimated" if estimated else ""
            hour, quarter = divmod(minute, 60)
            marker = ""
            if estimated:
                ink = "#ffffff" if level >= 3 else "#233d63"
                marker = (f'<path d="M{x + 1.5} {y + 20}h5" stroke="{ink}" stroke-width="1.25" '
                          'stroke-linecap="round" stroke-dasharray="1 2" pointer-events="none"/>')
            parts.append(
                f'<g><title>{name} {hour:02d}:{quarter:02d} · {percent}% full · '
                f'{len(values)} {dates}{details}</title><rect x="{x}" y="{y}" width="8" height="24" '
                f'rx="2" fill="{shades[level]}"/>{marker}</g>'
            )

    parts.append('<text x="24" y="370" font-size="12" font-weight="650">% full</text>')
    for index, (shade, label) in enumerate(zip(shades, ranges)):
        x = 105 + index * 75
        parts.append(f'<rect x="{x}" y="358" width="15" height="15" rx="3" fill="{shade}"/>'
                     f'<text x="{x + 21}" y="370" font-size="11" fill="#52647d">{label}</text>')
    parts.append(
        '<rect x="506" y="358" width="15" height="15" rx="3" fill="#b1d2fc"/>'
        '<path d="M509 369h9" stroke="#233d63" stroke-width="1.25" stroke-linecap="round" '
        'stroke-dasharray="1 2"/>'
        '<text x="527" y="370" font-size="11" fill="#52647d">Includes estimates</text>'
        f'<rect x="647" y="358" width="15" height="15" rx="3" fill="{missing}"/>'
        '<text x="668" y="370" font-size="11" fill="#52647d">Closed or no poll</text>'
        f'<text x="24" y="398" font-size="11" fill="#52647d">{escape(collection_status)}</text>'
        '</g></svg>'
    )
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
