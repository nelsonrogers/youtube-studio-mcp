"""How a video performed over its life: launch windows, peak, late spikes, trajectory.

Pure calculations on daily analytics rows, shared by the deep-analysis tools and the dataset export.

View counts need care. YouTube changed what a "view" is several times (see
:data:`VIEW_COUNT_CHANGES`), so raw ``views`` jump on those dates without more people watching.
``engagedViews`` kept the original definition, so everything that compares dates or videos here uses
``comparable_views``: engaged views where YouTube has them, plain views for older days.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from statistics import median
from typing import Any

from youtube_studio_mcp.analytics import Granularity, bucket_label, bucket_start, label_for
from youtube_studio_mcp.periods import PACIFIC

# --------------------------------------------------------------------------- view-count changes


@dataclass(frozen=True)
class ViewCountChange:
    day: date
    description: str


VIEW_COUNT_CHANGES = (
    ViewCountChange(date(2025, 3, 31), "Shorts views started counting every play or replay"),
    ViewCountChange(date(2026, 8, 24), "long-form and live views started counting from the first frame"),
    ViewCountChange(date(2026, 11, 16), "views started including several people watching one TV (co-views)"),
)
# From this day on, engagedViews is the only series that keeps the original definition.
ENGAGED_VIEWS_START = VIEW_COUNT_CHANGES[0].day


def view_count_notes(start: date, end: date) -> list[str]:
    """Warnings for each change of YouTube's view definition inside ``start``..``end``."""
    crossed = [change for change in VIEW_COUNT_CHANGES if start < change.day <= end]
    if not crossed:
        return []
    listed = "; ".join(f"{change.day.isoformat()}: {change.description}" for change in crossed)
    return [
        f"YouTube changed how it counts views during this range ({listed}). Raw views before and after "
        "are not comparable; compare engagedViews, which kept the original definition."
    ]


def comparable_views(row: dict[str, Any]) -> int:
    """Views under YouTube's original definition for one daily row (see the module docstring)."""
    views = int(row.get("views") or 0)
    engaged = row.get("engagedViews")
    if engaged is None:
        return views
    if str(row.get("day")) < ENGAGED_VIEWS_START.isoformat():
        return int(engaged) or views  # older days may have no engaged views, but views meant the same
    return int(engaged)


# --------------------------------------------------------------------------- publishing context


def published_moment(item: dict[str, Any]) -> datetime | None:
    """When viewers could first watch: the stream start for live videos, else the publish time."""
    live = item.get("liveStreamingDetails") or {}
    raw = live.get("actualStartTime") or (item.get("snippet") or {}).get("publishedAt")
    return datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None


def analytics_day(moment: datetime) -> date:
    """The day YouTube Analytics files this moment under (US Pacific)."""
    return moment.astimezone(PACIFIC).date()


def publish_context(moment: datetime, tz: tzinfo | None) -> dict[str, Any]:
    """Calendar facts about a publish time, in ``tz`` (None = this computer's timezone)."""
    local = moment.astimezone(tz)
    year, week, _ = local.isocalendar()
    return {
        "published_at_utc": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "published_local": local.isoformat(timespec="minutes"),
        "published_date": local.date().isoformat(),
        "published_weekday": local.strftime("%A"),
        "published_hour": local.hour,
        "published_month": local.strftime("%Y-%m"),
        "published_iso_week": f"{year}-W{week:02d}",
    }


# --------------------------------------------------------------------------- daily series

# Analytics API metric -> column name used by the deep-analysis tools and the dataset.
SUM_COLUMNS = {
    "views": "views",
    "engagedViews": "engaged_views",
    "estimatedMinutesWatched": "watch_minutes",
    "likes": "likes",
    "dislikes": "dislikes",
    "comments": "comments",
    "shares": "shares",
    "subscribersGained": "subscribers_gained",
    "subscribersLost": "subscribers_lost",
    "videosAddedToPlaylists": "added_to_playlists",
    "videosRemovedFromPlaylists": "removed_from_playlists",
    "estimatedRevenue": "estimated_revenue",
}
AVERAGE_COLUMNS = {
    "averageViewDuration": "avg_view_duration_seconds",
    "averageViewPercentage": "avg_view_percentage",
}


def _tidy(value: float) -> float | int:
    rounded = round(value, 4)
    return int(rounded) if float(rounded).is_integer() else rounded


def daily_series(rows: Sequence[dict[str, Any]], start: date, end: date) -> list[dict[str, Any]]:
    """One row per day from ``start`` (publish day) to ``end``, with zeros for days YouTube omits."""
    by_day = {str(row["day"]): row for row in rows}
    present = {name for row in rows for name in row}
    series: list[dict[str, Any]] = []
    cumulative = 0
    for offset in range((end - start).days + 1):
        day = (start + timedelta(days=offset)).isoformat()
        row = by_day.get(day, {"day": day})
        comparable = comparable_views(row)
        cumulative += comparable
        entry: dict[str, Any] = {
            "date": day,
            "days_since_publish": offset,
            "comparable_views": comparable,
            "cumulative_views": cumulative,
        }
        for metric, column in SUM_COLUMNS.items():
            if metric in present or metric == "views":
                entry[column] = _tidy(float(row.get(metric) or 0))
        for metric, column in AVERAGE_COLUMNS.items():
            if metric in present:
                entry[column] = row.get(metric)
        series.append(entry)
    return series


def summarize_days(days: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Totals over some days of a series; averages are weighted by comparable views."""
    if not days:
        return {}
    out: dict[str, Any] = {"comparable_views": sum(day["comparable_views"] for day in days)}
    for column in SUM_COLUMNS.values():
        if column in days[0]:
            out[column] = _tidy(sum(float(day[column]) for day in days))
    for column in AVERAGE_COLUMNS.values():
        if column in days[0]:
            weighted = [(float(d[column]), d["comparable_views"]) for d in days if d[column] is not None]
            weight = sum(w for _, w in weighted)
            out[column] = round(sum(v * w for v, w in weighted) / weight, 2) if weight else None
    return out


def bucket_series(series: Sequence[dict[str, Any]], granularity: Granularity) -> list[dict[str, Any]]:
    """The series summed by week/month/year (unchanged for ``day``)."""
    if granularity == "day":
        return [dict(day) for day in series]
    buckets: dict[date, list[dict[str, Any]]] = {}
    for day in series:
        buckets.setdefault(bucket_start(date.fromisoformat(day["date"]), granularity), []).append(day)
    return [
        {
            "period": bucket_label(start, granularity),
            "days_since_publish": days[0]["days_since_publish"],
            "days": len(days),
            **summarize_days(days),
            "cumulative_views": days[-1]["cumulative_views"],
        }
        for start, days in sorted(buckets.items())
    ]


def auto_granularity(days: int) -> Granularity:
    """A bucket size that keeps a series readable in a chat."""
    if days <= 35:
        return "day"
    return "week" if days <= 210 else "month"


# --------------------------------------------------------------------------- shape of a video's life

LAUNCH_WINDOWS = (1, 3, 7, 28, 90, 365)
MIN_VIEWS_FOR_SHAPE = 100

TRAJECTORIES = {
    "too_new": "Less than 28 days of data, too early to say.",
    "too_few_views": f"Fewer than {MIN_VIEWS_FOR_SHAPE} views, too few to say.",
    "late_bloomer": "Its best week started 28 or more days after publishing.",
    "evergreen": "90+ days old and its last 28 days still average 10% or more of its best week's daily views.",
    "front_loaded": "60% or more of its views to date came in the first 7 days.",
    "gradual": "Declined gradually after launch; none of the other patterns fit.",
}


def launch_windows(series: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """Totals for the first N days; None while the video is younger than the window."""
    total = sum(day["comparable_views"] for day in series)
    out: dict[str, dict[str, Any] | None] = {}
    for window in LAUNCH_WINDOWS:
        key = f"first_{window}_days" if window > 1 else "first_day"
        if len(series) < window:
            out[key] = None
            continue
        totals = summarize_days(series[:window])
        totals["pct_of_views_to_date"] = round(totals["comparable_views"] / total * 100, 1) if total else None
        out[key] = totals
    return out


def _days_to_reach(series: Sequence[dict[str, Any]], fraction: float) -> int:
    target = series[-1]["cumulative_views"] * fraction
    return next(n for n, day in enumerate(series, start=1) if day["cumulative_views"] >= target)


def shape(series: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """When the views came: peak day and week, days to 50%/90% of views, trajectory."""
    views = [int(day["comparable_views"]) for day in series]
    total = sum(views)
    if not total:
        return {"trajectory": "too_few_views", "trajectory_meaning": TRAJECTORIES["too_few_views"]}
    peak = max(range(len(views)), key=lambda i: views[i])
    span = min(7, len(views))
    week_totals = [sum(views[i : i + span]) for i in range(len(views) - span + 1)]
    best_week = max(range(len(week_totals)), key=lambda i: week_totals[i])
    recent = views[-28:]
    recent_average = sum(recent) / len(recent)
    peak_average = week_totals[best_week] / span

    if total < MIN_VIEWS_FOR_SHAPE:
        name = "too_few_views"
    elif len(views) < 28:
        name = "too_new"
    elif best_week >= 28:
        name = "late_bloomer"
    elif len(views) >= 90 and recent_average >= 0.1 * peak_average:
        name = "evergreen"
    elif sum(views[:7]) >= 0.6 * total:
        name = "front_loaded"
    else:
        name = "gradual"
    return {
        "trajectory": name,
        "trajectory_meaning": TRAJECTORIES[name],
        "peak_date": series[peak]["date"],
        "peak_days_since_publish": peak,
        "peak_day_views": views[peak],
        "best_week_start": series[best_week]["date"],
        "best_week_days_since_publish": best_week,
        "best_week_views": week_totals[best_week],
        "days_to_50pct_of_views": _days_to_reach(series, 0.5),
        "days_to_90pct_of_views": _days_to_reach(series, 0.9),
        "last_28_days_avg_daily_views": round(recent_average, 1),
    }


# --------------------------------------------------------------------------- spikes

SPIKE_BASELINE_DAYS = 14
SPIKE_FIRST_DAY = 7  # the launch week itself is not a spike


def find_spikes(series: Sequence[dict[str, Any]], *, limit: int = 5) -> list[dict[str, Any]]:
    """Moments after launch when daily views jumped to 2x+ their level of the previous two weeks.

    A spike lasts until views fall below 1.5x that level. Largest first (by extra views).
    """
    views = [int(day["comparable_views"]) for day in series]
    minimum_extra = max(25.0, 0.005 * sum(views))
    spikes: list[dict[str, Any]] = []
    index = SPIKE_FIRST_DAY
    while index < len(views):
        baseline = float(median(views[max(0, index - SPIKE_BASELINE_DAYS) : index]))
        if views[index] < 2 * baseline or views[index] - baseline < minimum_extra:
            index += 1
            continue
        stop = index + 1
        while stop < len(views) and views[stop] >= max(1.0, 1.5 * baseline):
            stop += 1
        peak = max(range(index, stop), key=lambda i: views[i])
        spikes.append(
            {
                "start_date": series[index]["date"],
                "peak_date": series[peak]["date"],
                "end_date": series[stop - 1]["date"],
                "still_ongoing": stop == len(views),
                "days_since_publish": index,
                "usual_daily_views": round(baseline, 1),
                "peak_daily_views": views[peak],
                "times_usual": round(views[peak] / baseline, 1) if baseline else None,
                "extra_views": round(sum(v - baseline for v in views[index:stop])),
            }
        )
        index = stop
    spikes.sort(key=lambda spike: spike["extra_views"], reverse=True)
    return spikes[:limit]


def spike_drivers(
    spike: dict[str, Any], source_rows: Sequence[dict[str, Any]], *, limit: int = 3
) -> list[dict[str, Any]]:
    """Traffic sources that gained the most during a spike, versus the two weeks before it.

    ``source_rows`` are daily rows with ``day``, ``insightTrafficSourceType`` and ``views``.
    """
    start, end = date.fromisoformat(spike["start_date"]), date.fromisoformat(spike["end_date"])
    before = start - timedelta(days=SPIKE_BASELINE_DAYS)
    length = (end - start).days + 1
    during: dict[str, float] = {}
    usual: dict[str, float] = {}
    for row in source_rows:
        day = date.fromisoformat(str(row["day"]))
        source, views = str(row["insightTrafficSourceType"]), float(row.get("views") or 0)
        if start <= day <= end:
            during[source] = during.get(source, 0) + views
        elif before <= day < start:
            usual[source] = usual.get(source, 0) + views / SPIKE_BASELINE_DAYS
    gains = {source: views - usual.get(source, 0) * length for source, views in during.items()}
    ranked = sorted(gains.items(), key=lambda item: item[1], reverse=True)
    return [
        {
            "source": source,
            "label": label_for("insightTrafficSourceType", source),
            "extra_views": round(gain),
        }
        for source, gain in ranked[:limit]
        if round(gain) > 0
    ]


# --------------------------------------------------------------------------- comparing videos

TYPICAL_WINDOWS = (7, 28)
TYPICAL_PREVIOUS = 10
TYPICAL_MINIMUM = 3


def rate_per_1000(count: Any, views: int) -> float | None:
    return round(float(count or 0) / views * 1000, 2) if views else None


def scorecard_metrics(series: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """The flat per-video numbers used to compare videos with each other."""
    totals = summarize_days(series)
    views = int(totals.get("comparable_views") or 0)
    windows = launch_windows(series)
    out: dict[str, Any] = {"days_of_data": len(series), **totals}
    for name in ("likes", "comments", "shares", "subscribers_gained"):
        out[f"{name}_per_1000_views"] = rate_per_1000(totals.get(name), views)
    for key, window in windows.items():
        out[f"views_{key}"] = window["comparable_views"] if window else None
    first_week = windows["first_7_days"]
    out["pct_of_views_in_first_7_days"] = first_week["pct_of_views_to_date"] if first_week else None
    shaped = shape(series)
    shaped.pop("trajectory_meaning")
    return {**out, **shaped}


def add_typical_comparison(cards: Sequence[dict[str, Any]]) -> None:
    """Add ``first_N_days_vs_typical``: the launch divided by the median launch of the (up to) 10
    previous videos of the same content type. 1.0 = typical, 2.0 = twice as good."""
    ordered = sorted(cards, key=lambda card: str(card.get("published_at_utc") or ""))
    earlier: dict[Any, list[dict[str, Any]]] = {}
    for card in ordered:
        peers = earlier.setdefault(card.get("content_type"), [])
        for window in TYPICAL_WINDOWS:
            key = f"views_first_{window}_days"
            known = [int(peer[key]) for peer in peers if peer.get(key) is not None][-TYPICAL_PREVIOUS:]
            typical = median(known) if len(known) >= TYPICAL_MINIMUM else 0
            value = card.get(key)
            card[f"first_{window}_days_vs_typical"] = (
                round(value / typical, 2) if typical and value is not None else None
            )
        peers.append(card)
