# PAC crowding tracker

Day-of-week heatmaps for the University of Waterloo PAC Fitness Centre. The tracker uses aggregate counts from the [Waterloo occupancy portal](https://warrior.uwaterloo.ca/FacilityOccupancy).

**Collection is pending data access approval.** Waterloo’s [crawler instructions](https://warrior.uwaterloo.ca/robots.txt) disallow general crawlers. The charts will stay empty until approved observations are available.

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

## Start collection

1. Ask [Waterloo Athletics](mailto:warriorsinfo@uwaterloo.ca) for approval to make one automated request every 15 minutes and publish area-level counts, or ask for an approved feed and historical export. The collector currently supports the occupancy portal’s HTML. A feed in a different format needs its own parser before activation.
2. Compare [calendar.json](calendar.json) with the [academic calendar](https://uwaterloo.ca/important-dates/undergraduate) and [PAC fitness centre hours](https://athletics.uwaterloo.ca/sports/2010/7/21/Facility_Hours.aspx). It currently contains verified fall 2026 regular-class dates and hours. Add confirmed hours for each new term and add reading weeks, holidays, and dates with special hours or closures to the exclusions. Chart cells remain blank outside configured terms.
3. Once approved, set the repository Actions variable `PAC_COLLECTION_APPROVED` to `true` and enable the **PAC occupancy** workflow if disabled. Run it manually with live collection selected, check the resulting CSV and charts, then verify the next scheduled run. Clearing the variable stops live requests.

The workflow runs at minutes 07, 22, 37, and 52. Standard GitHub-hosted runners are free in public repositories. No laptop process is required. GitHub can delay or drop scheduled runs and can disable schedules in inactive public repositories. The [Actions tab](https://github.com/Vigggy/pac-occupancy/actions) shows failures and run history.

Monthly files under `data/` contain the GitHub run ID, fetch time in UTC, optional source display time, area, headcount, and capacity. The portal shows a page-level time. Charts group fetch times in Waterloo local time because individual headcount timestamps are unavailable in the page. For an approved historical export, use the same column names with a unique synthetic run ID per timestamp and put rows in the matching Waterloo calendar month, then render the charts.
