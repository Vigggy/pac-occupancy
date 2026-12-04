# PAC crowding tracker

Day-of-week heatmaps for the University of Waterloo PAC Fitness Centre. The tracker uses aggregate counts from the [Waterloo occupancy portal](https://warrior.uwaterloo.ca/FacilityOccupancy).

The [Actions tab](https://github.com/Vigggy/pac-occupancy/actions) shows collection status and run history.
Each heatmap shows the latest successful snapshot in Waterloo time and flags when the portal keeps returning the same counts.

## Typical occupancy by day and hour

Each cell shows median percent full and the number of dates sampled, in Waterloo local time. All successful polls during configured opening hours are eligible, including polls that repeat the previous counts. Each date contributes one hourly value, using the median of its polls in that hour. Gray cells indicate closed hours or hours without eligible polls. Four full weeks with at least one observation on each day are required to remove the preliminary label.

![Free weights heatmap](charts/free-weights.svg)
![Cardio heatmap](charts/cardio.svg)
![Weight machines heatmap](charts/weight-machines.svg)
![Functional area heatmap](charts/functional.svg)
![Warrior Zone heatmap](charts/warrior-zone.svg)

## Run locally

Use Python 3.10 or newer. On Windows, run `python -m pip install tzdata` in your Python environment for the Toronto time zone.

```text
python -m unittest -v
python tracker.py charts
```

## Manage collection

The [Cloudflare timer](scheduler/) dispatches the GitHub workflow every 15 minutes.

Set the repository Actions variable `PAC_COLLECTION_ENABLED` to `true` to collect snapshots. Clearing the variable stops live requests. To fetch a snapshot on demand, use **Run workflow** and select **Collect one live snapshot**.

[calendar.json](calendar.json) contains verified fall 2026 regular-class dates and hours. Add confirmed opening hours for each new term using the [academic calendar](https://uwaterloo.ca/important-dates/undergraduate) and [PAC fitness centre hours](https://athletics.uwaterloo.ca/sports/2010/7/21/Facility_Hours.aspx). Add reading weeks, holidays, and special hours or closures to the exclusions. Chart cells remain blank outside configured terms.

Cloudflare schedules a dispatch at minutes 03, 18, 33, and 48 UTC. Standard GitHub-hosted runners are free in public repositories, and Cloudflare Workers Free covers this timer. The collection runs in the cloud. The charts and calendar use Waterloo local time.

Monthly files under `data/` contain the GitHub run ID, fetch time in UTC, optional source display time, area, headcount, and capacity. The portal provides a page-level time that can advance while the headcounts stay flat. The charts group polls by their fetch time in Waterloo local time (EST or EDT). Each poll reflects the counts the portal was showing at that time. For an approved historical export, use the same column names with a unique synthetic run ID per timestamp and put rows in the matching Waterloo calendar month, then render the charts.
