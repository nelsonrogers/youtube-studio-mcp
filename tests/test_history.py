"""The maths behind launch windows, trajectories, spikes and comparisons."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from youtube_studio_mcp.history import (
    add_typical_comparison,
    analytics_day,
    bucket_series,
    comparable_views,
    daily_series,
    find_spikes,
    launch_windows,
    publish_context,
    published_moment,
    scorecard_metrics,
    shape,
    spike_drivers,
    summarize_days,
    view_count_notes,
)

START = date(2026, 1, 1)


def series_of(views: list[int], start: date = START) -> list[dict[str, Any]]:
    rows = [{"day": (start + timedelta(days=i)).isoformat(), "views": v} for i, v in enumerate(views)]
    return daily_series(rows, start, start + timedelta(days=len(views) - 1))


def test_publish_context_uses_the_audience_timezone() -> None:
    moment = datetime(2026, 5, 1, 22, 30, tzinfo=UTC)  # a Friday evening in UTC
    paris = publish_context(moment, ZoneInfo("Europe/Paris"))
    assert (paris["published_date"], paris["published_weekday"], paris["published_hour"]) == (
        "2026-05-02",
        "Saturday",
        0,
    )
    assert paris["published_at_utc"] == "2026-05-01T22:30:00Z" and paris["published_iso_week"] == "2026-W18"
    # YouTube Analytics files the same moment under the previous Pacific day after midnight UTC.
    assert analytics_day(datetime(2026, 5, 2, 3, 0, tzinfo=UTC)) == date(2026, 5, 1)


def test_live_videos_are_published_when_the_stream_starts() -> None:
    item = {
        "snippet": {"publishedAt": "2026-05-01T08:00:00Z"},
        "liveStreamingDetails": {"actualStartTime": "2026-05-03T18:00:00Z"},
    }
    assert published_moment(item) == datetime(2026, 5, 3, 18, tzinfo=UTC)
    assert published_moment({"snippet": {}}) is None


def test_comparable_views_ignore_the_new_counting() -> None:
    assert comparable_views({"day": "2026-10-01", "views": 130, "engagedViews": 100}) == 100
    assert comparable_views({"day": "2026-10-01", "views": 3, "engagedViews": 0}) == 0
    assert comparable_views({"day": "2024-10-01", "views": 130, "engagedViews": 0}) == 130
    assert comparable_views({"day": "2026-10-01", "views": 130}) == 130


def test_view_count_notes_only_when_a_change_is_inside_the_range() -> None:
    assert view_count_notes(date(2026, 9, 1), date(2026, 10, 1)) == []
    assert view_count_notes(date(2026, 8, 24), date(2026, 9, 1)) == []  # already the new definition
    (note,) = view_count_notes(date(2026, 8, 1), date(2026, 12, 1))
    assert "2026-08-24" in note and "2026-11-16" in note and "2025-03-31" not in note


def test_daily_series_fills_days_youtube_omits() -> None:
    rows = [
        {"day": "2026-01-01", "views": 10, "averageViewDuration": 60, "likes": 1},
        {"day": "2026-01-03", "views": 30, "averageViewDuration": 100, "likes": 2},
    ]
    series = daily_series(rows, START, date(2026, 1, 4))
    assert [d["comparable_views"] for d in series] == [10, 0, 30, 0]
    assert [d["cumulative_views"] for d in series] == [10, 10, 40, 40]
    assert series[1]["avg_view_duration_seconds"] is None and series[1]["likes"] == 0
    totals = summarize_days(series)
    assert totals["likes"] == 3 and totals["avg_view_duration_seconds"] == 90  # weighted by views


def test_launch_windows_wait_until_the_window_is_complete() -> None:
    windows = launch_windows(series_of([100, 50, 25, 10, 5, 5, 5, 0, 0, 0]))
    assert windows["first_day"] and windows["first_day"]["comparable_views"] == 100
    assert windows["first_7_days"] and windows["first_7_days"]["pct_of_views_to_date"] == 100.0
    assert windows["first_28_days"] is None


@pytest.mark.parametrize(
    ("views", "expected"),
    [
        ([500] * 5, "too_new"),
        ([1] * 40, "too_few_views"),
        ([1000, 500, 200, 100, 50, 20, 10] + [2] * 100, "front_loaded"),
        ([100] * 7 + [40] * 113, "evergreen"),
        ([10] * 40 + [500] * 7 + [10] * 60, "late_bloomer"),
        ([100] * 28 + [1] * 80, "gradual"),
        ([0] * 30, "too_few_views"),
    ],
)
def test_trajectories(views: list[int], expected: str) -> None:
    assert shape(series_of(views))["trajectory"] == expected


def test_shape_reports_when_the_views_came() -> None:
    result = shape(series_of([10, 80, 10] + [0] * 30))
    assert (result["peak_date"], result["peak_days_since_publish"]) == ("2026-01-02", 1)
    assert result["days_to_50pct_of_views"] == 2 and result["days_to_90pct_of_views"] == 2


def test_spikes_and_what_drove_them() -> None:
    views = [900, 400, 200, 100, 100, 100, 100] + [50] * 33 + [400, 800, 300] + [50] * 20
    series = series_of(views)
    (spike,) = find_spikes(series)
    assert (spike["start_date"], spike["peak_date"], spike["end_date"]) == (
        "2026-02-10",
        "2026-02-11",
        "2026-02-12",
    )
    assert spike["times_usual"] == 16.0 and spike["extra_views"] == 1350 and not spike["still_ongoing"]
    sources = []
    for day in series:
        in_spike = spike["start_date"] <= day["date"] <= spike["end_date"]
        sources.append({"day": day["date"], "insightTrafficSourceType": "YT_SEARCH", "views": 50})
        sources.append(
            {"day": day["date"], "insightTrafficSourceType": "EXT_URL", "views": 450 if in_spike else 0}
        )
    assert spike_drivers(spike, sources) == [
        {"source": "EXT_URL", "label": "External websites & apps", "extra_views": 1350}
    ]


def test_quiet_videos_have_no_spikes() -> None:
    assert find_spikes(series_of([500, 100] + [1, 3, 0, 4, 1] * 12)) == []
    assert find_spikes(series_of([10])) == [] and shape(series_of([0]))["trajectory"] == "too_few_views"


def test_weekly_buckets_keep_the_totals() -> None:
    series = series_of([10] * 20)
    weeks = bucket_series(series, "week")
    assert sum(w["comparable_views"] for w in weeks) == 200 and weeks[-1]["cumulative_views"] == 200
    assert [w["days"] for w in weeks] == [4, 7, 7, 2]  # 2026-01-01 is a Thursday


def test_launches_are_compared_with_earlier_videos_of_the_same_type() -> None:
    cards = [
        {
            "published_at_utc": f"2026-01-{n + 1:02d}T00:00:00Z",
            "content_type": "Shorts" if n == 4 else "Videos",
            **scorecard_metrics(series_of([views] * 10)),
        }
        for n, views in enumerate([100, 100, 100, 300, 5000, 100])
    ]
    add_typical_comparison(list(reversed(cards)))
    assert [card["first_7_days_vs_typical"] for card in cards] == [None, None, None, 3.0, None, 1.0]
    assert cards[0]["first_28_days_vs_typical"] is None
