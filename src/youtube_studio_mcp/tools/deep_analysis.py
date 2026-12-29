"""Deep analysis of individual videos: life story, comparable scorecards, transcripts."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Annotated, Any, Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from youtube_studio_mcp.analytics import (
    Granularity,
    add_shares,
    bucket_label,
    bucket_start,
    label_for,
    run_report,
    video_filter,
)
from youtube_studio_mcp.captions import TRANSCRIPT_QUOTA_COST, fetch_transcript
from youtube_studio_mcp.context import (
    READ_ONLY,
    AppContext,
    SaveToArg,
    TimezoneArg,
    require_manage_scope,
    tool_errors,
)
from youtube_studio_mcp.history import (
    ENGAGED_VIEWS_START,
    add_typical_comparison,
    analytics_day,
    auto_granularity,
    bucket_series,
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
from youtube_studio_mcp.periods import DateRange, PeriodError, parse_date, resolve_timezone
from youtube_studio_mcp.tools.analytics import CONTENT_TYPE_VALUES, ContentType, classify_videos
from youtube_studio_mcp.tools.content import topic_names
from youtube_studio_mcp.youtube import (
    VIDEO_PARTS,
    YouTubeAPIError,
    get_videos,
    list_playlist_video_ids,
    summarize_video,
)

T = TypeVar("T")
R = TypeVar("R")

ANALYTICS_WORKERS = 4
MAX_UPLOADS = 20_000  # YouTube lists at most this many items per playlist
MAX_SCORECARDS = 50

CORE_DAILY_METRICS = (
    "views",
    "estimatedMinutesWatched",
    "averageViewDuration",
    "averageViewPercentage",
    "likes",
    "dislikes",
    "comments",
    "shares",
    "subscribersGained",
    "subscribersLost",
)
ENGAGED = ("engagedViews",)
PLAYLIST_ADDS = ("videosAddedToPlaylists", "videosRemovedFromPlaylists")

# The categories creators can choose from; the API only returns their number.
CATEGORIES = {
    "1": "Film & Animation",
    "2": "Autos & Vehicles",
    "10": "Music",
    "15": "Pets & Animals",
    "17": "Sports",
    "19": "Travel & Events",
    "20": "Gaming",
    "22": "People & Blogs",
    "23": "Comedy",
    "24": "Entertainment",
    "25": "News & Politics",
    "26": "Howto & Style",
    "27": "Education",
    "28": "Science & Technology",
    "29": "Nonprofits & Activism",
}
GUESSED_TYPES = {"short": "Shorts", "video": "Videos", "live": "Live"}

VIEWS_NOTE = (
    "comparable_views counts views under YouTube's original definition on every date (YouTube calls these "
    "engaged views); use it to compare videos or periods. views is the headline count shown publicly."
)
DAY_NOTE = (
    "Days are US Pacific days, so the publish day is usually partial. YouTube's API has no hourly view data."
)

# The columns get_video_scorecards returns in chat; save_to gets all of them.
SCORECARD_COLUMNS = (
    "video_id",
    "title",
    "content_type",
    "duration_seconds",
    "published_local",
    "published_weekday",
    "published_hour",
    "days_since_previous_upload",
    "days_of_data",
    "comparable_views",
    "views_first_day",
    "views_first_7_days",
    "views_first_28_days",
    "first_7_days_vs_typical",
    "first_28_days_vs_typical",
    "trajectory",
    "peak_days_since_publish",
    "days_to_50pct_of_views",
    "last_28_days_avg_daily_views",
    "avg_view_percentage",
    "avg_view_duration_seconds",
    "likes_per_1000_views",
    "comments_per_1000_views",
    "shares_per_1000_views",
    "subscribers_gained_per_1000_views",
)

# ------------------------------------------------------------------------------- shared helpers


def map_concurrently(fn: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """``fn`` of every item, in order, on a few threads. Stops at the first exception and raises it.

    Uses daemon threads because Python waits for a ThreadPoolExecutor's whole queue at exit, which
    would keep the server running long after the client closed it during an export.
    """
    results: dict[int, R] = {}
    errors: list[Exception] = []
    pending = iter(enumerate(items))
    lock = threading.Lock()

    def work() -> None:
        while not errors:
            with lock:
                entry = next(pending, None)
            if entry is None:
                return
            try:
                results[entry[0]] = fn(entry[1])
            except Exception as exc:  # noqa: BLE001 - re-raised in the calling thread
                errors.append(exc)

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(ANALYTICS_WORKERS, len(items)))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        raise errors[0]
    return [results[index] for index in range(len(items))]


@dataclass
class CatalogVideo:
    video_id: str
    item: dict[str, Any]
    published: datetime | None
    days_since_previous_upload: float | None = None

    @property
    def is_scheduled(self) -> bool:
        return bool((self.item.get("status") or {}).get("publishAt"))


def load_catalog(ctx: AppContext) -> list[CatalogVideo]:
    """Every upload, newest first, with the gap since the previous video viewers could see."""
    ids = list_playlist_video_ids(ctx.api, ctx.uploads_playlist_id(), MAX_UPLOADS)
    items = get_videos(ctx.api, ids, parts=f"{VIDEO_PARTS},topicDetails")
    videos = [CatalogVideo(str(item["id"]), item, published_moment(item)) for item in items]
    previous: datetime | None = None
    visible = [
        (video.published, video)
        for video in videos
        if video.published and (video.item.get("status") or {}).get("privacyStatus") != "private"
    ]
    for published, video in sorted(visible, key=lambda pair: pair[0]):
        if previous:
            video.days_since_previous_upload = round((published - previous).total_seconds() / 86400, 1)
        previous = published
    videos.sort(key=lambda v: str(v.published or ""), reverse=True)
    return videos


def content_type_codes(ctx: AppContext, *, video_count: int) -> dict[str, str]:
    """YouTube's own content type per video. One ranking covers 200 videos per type, so bigger
    channels also get one ranking per year."""
    everything = ctx.resolve("all_time", None, None)
    codes = classify_videos(ctx, everything)
    if video_count > 200:
        for year in range(everything.start.year, everything.end.year + 1):
            part = DateRange(
                max(everything.start, date(year, 1, 1)), min(everything.end, date(year, 12, 31)), str(year)
            )
            for video_id, code in classify_videos(ctx, part).items():
                codes.setdefault(video_id, code)
    return codes


def video_facts(video: CatalogVideo, code: str | None, tz: tzinfo | None) -> dict[str, Any]:
    """Everything known about a video apart from its performance."""
    summary = summarize_video(video.item)
    snippet = video.item.get("snippet") or {}
    category = str(summary["category_id"] or "")
    return {
        "video_id": video.video_id,
        "title": summary["title"],
        "url": summary["url"],
        "content_type": label_for("creatorContentType", code)
        if code
        else GUESSED_TYPES.get(summary["format"], "Unknown"),
        "content_type_is_guess": code is None,
        "privacy_status": summary["privacy_status"],
        **(publish_context(video.published, tz) if video.published else {}),
        "days_since_previous_upload": video.days_since_previous_upload,
        "duration_seconds": summary["duration_seconds"],
        "category": CATEGORIES.get(category, category or None),
        "language": summary["default_language"],
        "has_captions": (video.item.get("contentDetails") or {}).get("caption") == "true",
        "topics": topic_names((video.item.get("topicDetails") or {}).get("topicCategories")),
        "tags": summary["tags"],
        "thumbnail_url": summary["thumbnail_url"],
        "description": snippet.get("description"),
        "public_views": summary["views"],
        "public_likes": summary["likes"],
        "public_comments": summary["comments"],
    }


def life_range(ctx: AppContext, video: CatalogVideo) -> DateRange | None:
    """Publish day to the latest complete day, or None when there is no analytics data yet."""
    if video.published is None or video.is_scheduled:
        return None
    try:
        return ctx.resolve(None, analytics_day(video.published).isoformat(), None)
    except PeriodError:
        return None


def daily_rows(
    ctx: AppContext, date_range: DateRange, *, video_id: str | None = None
) -> list[dict[str, Any]]:
    """Daily metrics for a video or the channel, with engaged views wherever YouTube has them."""

    def run(part: DateRange, optional: tuple[str, ...]) -> list[dict[str, Any]]:
        return run_report(
            ctx.api,
            part,
            [*CORE_DAILY_METRICS, *optional],
            dimensions=["day"],
            filters=video_filter([video_id]) if video_id else None,
            sort="day",
        ).rows

    def run_with_fallback(part: DateRange) -> list[dict[str, Any]]:
        for optional in ((*ENGAGED, *PLAYLIST_ADDS), ENGAGED, PLAYLIST_ADDS):
            try:
                return run(part, optional)
            except YouTubeAPIError as exc:
                if exc.status != 400:
                    raise
        return run(part, ())

    if date_range.start < ENGAGED_VIEWS_START <= date_range.end:
        try:
            return run(date_range, (*ENGAGED, *PLAYLIST_ADDS))
        except YouTubeAPIError as exc:
            if exc.status != 400:
                raise
        # Older dates may reject engagedViews: don't lose it for the recent ones.
        day_before = ENGAGED_VIEWS_START - timedelta(days=1)
        return run_with_fallback(DateRange(date_range.start, day_before, "before")) + run_with_fallback(
            DateRange(ENGAGED_VIEWS_START, date_range.end, "after")
        )
    return run_with_fallback(date_range)


def daily_source_rows(ctx: AppContext, date_range: DateRange, video_id: str | None) -> list[dict[str, Any]]:
    return run_report(
        ctx.api,
        date_range,
        ["views", "estimatedMinutesWatched"],
        dimensions=["day", "insightTrafficSourceType"],
        filters=video_filter([video_id]) if video_id else None,
        sort="day",
    ).rows


def sum_sources(rows: Sequence[dict[str, Any]], *, until: date | None = None) -> list[dict[str, Any]]:
    """Views and watch time per traffic source over daily rows (up to and including ``until``)."""
    sums: dict[str, list[float]] = {}
    for row in rows:
        if until and str(row["day"]) > until.isoformat():
            continue
        bucket = sums.setdefault(str(row["insightTrafficSourceType"]), [0.0, 0.0])
        bucket[0] += float(row.get("views") or 0)
        bucket[1] += float(row.get("estimatedMinutesWatched") or 0)
    return source_table((source, views, minutes) for source, (views, minutes) in sums.items())


def source_table(totals: Any) -> list[dict[str, Any]]:
    out = [
        {
            "source": source,
            "label": label_for("insightTrafficSourceType", source),
            "views": round(views),
            "watch_minutes": round(minutes),
        }
        for source, views, minutes in totals
        if views
    ]
    out.sort(key=lambda row: row["views"], reverse=True)
    add_shares(out, "views")
    return out


def _sources_over_time(
    rows: Sequence[dict[str, Any]], start: date, end: date, granularity: Granularity
) -> list[dict[str, Any]]:
    """Views per period with one column per traffic source."""
    sources = [row["source"] for row in sum_sources(rows)]
    by_day: dict[str, dict[str, float]] = {}
    for row in rows:
        by_day.setdefault(str(row["day"]), {})[str(row["insightTrafficSourceType"])] = float(row["views"])
    periods: dict[str, dict[str, Any]] = {}
    for bucket in bucket_series(daily_series([], start, end), granularity):
        periods[bucket.get("period") or bucket["date"]] = dict.fromkeys(sources, 0)
    for day, values in by_day.items():
        key = bucket_label(bucket_start(date.fromisoformat(day), granularity), granularity)
        if key in periods:
            for source, views in values.items():
                if source in periods[key]:
                    periods[key][source] += round(views)
    return [{"period": period, **values} for period, values in periods.items()]


# ------------------------------------------------------------------------------- tools


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(title="Video life story", annotations=READ_ONLY)
    @tool_errors
    def get_video_history(
        video_id: Annotated[str, Field(description="The video to analyse (one ID).")],
        granularity: Annotated[
            Literal["auto", "day", "week", "month", "year"],
            Field(description="Bucket size of the returned series; auto keeps it readable."),
        ] = "auto",
        traffic_over_time: Annotated[
            bool, Field(description="Also return views per traffic source for every period.")
        ] = False,
        timezone: TimezoneArg = None,
        save_to: SaveToArg = None,
    ) -> dict[str, Any]:
        """How one video performed from publishing until now: exact publish date, weekday and hour;
        results after the first day and the first 3, 7, 28, 90 and 365 days; when views peaked;
        whether it was front-loaded, evergreen or a late bloomer; later spikes with their dates and
        the traffic sources behind them (use the dates to look for news or events that explain
        them); which sources drove the launch; and views, watch time, likes, dislikes, comments,
        shares and subscribers over time. save_to gets the full day-by-day series."""
        tz = resolve_timezone(timezone)
        items = get_videos(ctx.api, [video_id], parts=f"{VIDEO_PARTS},topicDetails")
        if not items:
            raise ToolError(f"Video {video_id} was not found on this channel.")
        video = CatalogVideo(video_id, items[0], published_moment(items[0]))
        date_range = life_range(ctx, video)
        if date_range is None:
            raise ToolError(
                "No analytics yet: the video is unpublished or was published in the last ~3 days. "
                "get_videos_details has its live public counts."
            )
        series = daily_series(
            daily_rows(ctx, date_range, video_id=video_id), date_range.start, date_range.end
        )
        source_rows = daily_source_rows(ctx, date_range, video_id)
        try:
            kinds = run_report(
                ctx.api,
                date_range,
                ["views"],
                dimensions=["creatorContentType"],
                filters=video_filter([video_id]),
            ).rows
        except YouTubeAPIError as exc:
            if exc.status != 400:
                raise
            kinds = []
        code = max(kinds, key=lambda row: float(row["views"]))["creatorContentType"] if kinds else None
        facts = video_facts(video, code, tz)
        for name in ("description", "days_since_previous_upload"):
            facts.pop(name)

        spikes = find_spikes(series)
        for spike in spikes:
            spike["driven_by"] = spike_drivers(spike, source_rows)
        bucket: Granularity = auto_granularity(len(series)) if granularity == "auto" else granularity
        result: dict[str, Any] = {
            "video": facts,
            "date_range": date_range.to_dict(),
            "totals": summarize_days(series),
            "launch": launch_windows(series),
            "shape": shape(series),
            "spikes_after_launch": spikes,
            "traffic_sources": {
                "first_7_days": sum_sources(source_rows, until=date_range.start + timedelta(days=6)),
                "first_28_days": sum_sources(source_rows, until=date_range.start + timedelta(days=27)),
                "lifetime": sum_sources(source_rows),
            },
            "granularity": bucket,
            "series": bucket_series(series, bucket),
            "notes": [VIEWS_NOTE, DAY_NOTE, *view_count_notes(date_range.start, date_range.end)],
        }
        if traffic_over_time:
            result["traffic_sources_over_time"] = _sources_over_time(
                source_rows, date_range.start, date_range.end, bucket
            )
        if save_to:
            result["saved_to"] = ctx.save_rows(series, save_to, default_stem=f"history-{video_id}")
        return result

    @mcp.tool(title="Compare video launches", annotations=READ_ONLY)
    @tool_errors
    def get_video_scorecards(
        video_ids: Annotated[
            list[str] | None,
            Field(max_length=MAX_SCORECARDS, description="Specific videos. Omit for the newest uploads."),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=MAX_SCORECARDS, description="How many videos.")] = 20,
        content_type: Annotated[
            ContentType | None, Field(description="Only Shorts, regular videos, or live streams.")
        ] = None,
        published_after: Annotated[
            str | None, Field(description="Only videos published on/after YYYY-MM-DD.")
        ] = None,
        published_before: Annotated[
            str | None, Field(description="Only videos published on/before YYYY-MM-DD.")
        ] = None,
        timezone: TimezoneArg = None,
        save_to: SaveToArg = None,
    ) -> dict[str, Any]:
        """Compare videos fairly, whatever their age: one row per video with publish weekday and
        hour, days since the previous upload, views in the first day, 7 and 28 days, the launch
        versus the channel's typical launch (1.0 = typical), trajectory (evergreen, front-loaded,
        late bloomer, ...), retention and likes, comments, shares and subscribers per 1,000 views.
        Best starting point for "what works and what doesn't" and "when should I post". For the
        whole channel use export_channel_dataset."""
        tz = resolve_timezone(timezone)
        after = parse_date(published_after, "published_after") if published_after else None
        before = parse_date(published_before, "published_before") if published_before else None
        catalog = load_catalog(ctx)
        codes = content_type_codes(ctx, video_count=len(catalog))
        wanted = set(video_ids or [])
        chosen: list[tuple[CatalogVideo, dict[str, Any]]] = []
        for video in catalog:
            if len(chosen) >= (len(wanted) or limit):
                break
            if (wanted and video.video_id not in wanted) or video.published is None or video.is_scheduled:
                continue
            code = codes.get(video.video_id)
            facts = video_facts(video, code, tz)
            day = date.fromisoformat(facts["published_date"])
            if (after and day < after) or (before and day > before):
                continue
            expected = CONTENT_TYPE_VALUES[content_type] if content_type else None
            if expected and facts["content_type"] != label_for("creatorContentType", expected):
                continue
            chosen.append((video, facts))

        def card(entry: tuple[CatalogVideo, dict[str, Any]]) -> dict[str, Any]:
            video, facts = entry
            date_range = life_range(ctx, video)
            if date_range is None:
                return {**facts, "days_of_data": 0, "trajectory": "too_new"}
            rows = daily_rows(ctx, date_range, video_id=video.video_id)
            return {**facts, **scorecard_metrics(daily_series(rows, date_range.start, date_range.end))}

        cards = map_concurrently(card, chosen)
        add_typical_comparison(cards)
        result: dict[str, Any] = {
            "count": len(cards),
            "videos": [{name: row.get(name) for name in SCORECARD_COLUMNS} for row in cards],
            "notes": [
                "views_first_* use comparable_views. " + VIEWS_NOTE,
                "*_vs_typical divides by the median of up to 10 previous videos of the same type among "
                "those listed, so the oldest ones have none; list more videos for a better baseline.",
                DAY_NOTE,
            ],
        }
        if wanted:
            found = {row["video_id"] for row in cards}
            result["not_found"] = [vid for vid in video_ids or [] if vid not in found]
        if save_to:
            result["saved_to"] = ctx.save_rows(cards, save_to, default_stem="video-scorecards")
        return result

    @mcp.tool(title="Video transcript", annotations=READ_ONLY)
    @tool_errors
    def get_transcript(
        video_id: Annotated[str, Field(description="One of the channel's own videos.")],
        language: Annotated[
            str | None, Field(description="Caption language, e.g. 'fr'. Default: the spoken language.")
        ] = None,
        timestamps: Annotated[bool, Field(description="Start a paragraph with [m:ss] every ~30 s.")] = True,
    ) -> dict[str, Any]:
        """What is said in one of the channel's videos, from its captions (hand-made or automatic).
        Combine with get_audience_retention to see what was being said when viewers left or
        rewatched. Costs 250 of the default 10,000 daily quota units. Requires the optional 'manage'
        permission (`youtube-studio-mcp auth --comments`)."""
        require_manage_scope(ctx, purpose="Reading captions")
        transcript = fetch_transcript(ctx.api, video_id, language)
        if transcript is None:
            raise ToolError(
                f"No captions{f' in {language!r}' if language else ''} for video {video_id} "
                "(automatic captions can take a while after upload)."
            )
        return {
            "video_id": video_id,
            "language": transcript.language,
            "auto_generated": transcript.auto_generated,
            "available_languages": transcript.available_languages,
            "transcript": transcript.text(timestamps=timestamps),
            "quota_units_used": TRANSCRIPT_QUOTA_COST,
        }
