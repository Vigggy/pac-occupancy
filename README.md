# PAC crowding tracker

Day-of-week heatmaps for the University of Waterloo PAC Fitness Centre. The tracker uses aggregate counts from the [Waterloo occupancy portal](https://warrior.uwaterloo.ca/FacilityOccupancy).

The [Actions tab](https://github.com/Vigggy/pac-occupancy/actions) shows collection status and run history.

## Typical occupancy by day and hour

Each cell shows median percent full and the number of dates sampled, in Waterloo local time. A date contributes one reading per hour, using the median of the successful snapshots in that hour. Gray cells have no eligible readings. Four full weeks with at least one observation on each day are required to remove the preliminary label.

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

The [Cloudflare timer](scheduler/) is ready for deployment. GitHub still provides the schedule until the Cloudflare cutover.

Set the repository Actions variable `PAC_COLLECTION_ENABLED` to `true` to collect snapshots. Clearing the variable stops live requests. To fetch a snapshot on demand, use **Run workflow** and select **Collect one live snapshot**.

[calendar.json](calendar.json) contains verified fall 2026 regular-class dates and hours. Add confirmed opening hours for each new term using the [academic calendar](https://uwaterloo.ca/important-dates/undergraduate) and [PAC fitness centre hours](https://athletics.uwaterloo.ca/sports/2010/7/21/Facility_Hours.aspx). Add reading weeks, holidays, and special hours or closures to the exclusions. Chart cells remain blank outside configured terms.

GitHub schedules the workflow every 15 minutes at minutes 03, 18, 33, and 48. The charts and calendar still use Waterloo local time. Standard GitHub-hosted runners are free in public repositories. No laptop process is required. GitHub can delay or drop scheduled runs and can disable schedules in inactive public repositories.

Monthly files under `data/` contain the GitHub run ID, fetch time in UTC, optional source display time, area, headcount, and capacity. The portal shows a page-level time. Charts group fetch times in Waterloo local time because individual headcount timestamps are unavailable in the page. For an approved historical export, use the same column names with a unique synthetic run ID per timestamp and put rows in the matching Waterloo calendar month, then render the charts.
