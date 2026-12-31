"""Deep-analysis tools and the dataset export, through the MCP client and the fake API."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from google.oauth2.credentials import Credentials
from mcp import Client

from tests.fakes import FakeYouTubeAPI
from tests.test_server import MANAGE, call, call_error
from youtube_studio_mcp import cli
from youtube_studio_mcp.auth import (
    ANALYTICS_MONETARY_READONLY,
    ANALYTICS_READONLY,
    YOUTUBE_READONLY,
    TokenStore,
)
from youtube_studio_mcp.captions import parse_srt
from youtube_studio_mcp.context import AppContext
from youtube_studio_mcp.periods import DateRange
from youtube_studio_mcp.tools import account, dataset
from youtube_studio_mcp.tools.deep_analysis import daily_rows, map_concurrently
from youtube_studio_mcp.tools.impressions import load_reach_rows
from youtube_studio_mcp.youtube import YouTubeAPIError

pytestmark = pytest.mark.anyio
FULL_ACCESS = [YOUTUBE_READONLY, ANALYTICS_READONLY, ANALYTICS_MONETARY_READONLY, MANAGE]


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


async def test_video_history(client: Client, tmp_path: Path) -> None:
    result = await call(
        client,
        "get_video_history",
        video_id="vid00000020",
        timezone="Europe/Paris",
        granularity="day",
        traffic_over_time=True,
        save_to="history.csv",
    )
    # Published 82 days before 2026-11-11 at 16:00 UTC.
    assert result["video"]["published_local"] == "2026-08-21T18:00+02:00"
    assert result["video"]["published_weekday"] == "Friday" and result["video"]["content_type"]
    assert result["date_range"]["start_date"] == "2026-08-21"
    assert result["granularity"] == "day" and len(result["series"]) == result["date_range"]["days"] == 80
    assert result["launch"]["first_7_days"]["shares"] > 0 and result["launch"]["first_90_days"] is None
    assert result["totals"]["comparable_views"] == result["series"][-1]["cumulative_views"]
    sources = result["traffic_sources"]
    assert sources["first_7_days"][0]["views"] < sources["lifetime"][0]["views"]
    assert set(result["traffic_sources_over_time"][0]) > {"period", "YT_SEARCH"}
    assert any("2026-08-24" in note for note in result["notes"])  # the counting change is flagged
    assert len(read_csv(Path(result["saved_to"]))) == 80
    automatic = await call(client, "get_video_history", video_id="vid00000020")
    assert automatic["granularity"] == "week" and len(automatic["series"]) == 12
    assert sum(week["views"] for week in automatic["series"]) == result["totals"]["views"]


async def test_video_history_errors(client: Client) -> None:
    assert "not found" in await call_error(client, "get_video_history", video_id="nope")
    assert "last ~3 days" in await call_error(client, "get_video_history", video_id="vid00000000")
    assert "Unknown timezone" in await call_error(
        client, "get_video_history", video_id="vid00000020", timezone="Paris"
    )


async def test_scorecards(client: Client) -> None:
    result = await call(client, "get_video_scorecards", limit=12, timezone="UTC")
    videos = result["videos"]
    assert result["count"] == 12 and videos[0]["days_of_data"] == 0  # published 2 days ago
    assert videos[1]["days_since_previous_upload"] == 4.0 and videos[1]["published_hour"] == 16
    assert videos[1]["views_first_day"] and videos[1]["views_first_7_days"] is None
    assert videos[2]["views_first_7_days"] and videos[2]["first_7_days_vs_typical"]
    shorts = await call(client, "get_video_scorecards", limit=5, content_type="shorts")
    assert {v["content_type"] for v in shorts["videos"]} == {"Shorts"}
    picked = await call(client, "get_video_scorecards", video_ids=["vid00000030", "gone"])
    assert picked["count"] == 1 and picked["not_found"] == ["gone"]


async def test_scorecards_by_publish_date(client: Client) -> None:
    result = await call(
        client, "get_video_scorecards", published_after="2026-09-01", published_before="2026-09-30"
    )
    assert 6 <= result["count"] <= 8
    assert all(v["published_local"].startswith("2026-09") for v in result["videos"])


def test_engaged_views_survive_when_old_dates_reject_them(settings: Any) -> None:
    api = FakeYouTubeAPI(engaged_views_since=date(2025, 3, 31))
    rows = daily_rows(
        AppContext(settings=settings, api=api),
        DateRange(date(2025, 3, 1), date(2025, 4, 30), "test"),
        video_id="vid00000001",
    )
    assert [row["day"] for row in rows] == sorted({row["day"] for row in rows}) and len(rows) == 61
    assert "engagedViews" not in rows[0] and rows[-1]["engagedViews"] > 0


async def test_transcript(make_client: Callable[..., Client]) -> None:
    async with make_client(FakeYouTubeAPI(granted=FULL_ACCESS)) as client:
        result = await call(client, "get_transcript", video_id="vid00000001")
        # Spoken language (from the automatic track), but the hand-made captions.
        assert result["language"] == "fr-FR" and result["auto_generated"] is False
        assert (
            result["transcript"] == "[0:00] Hello and welcome to the studio & more\n[1:05] See you next time"
        )
        english = await call(
            client, "get_transcript", video_id="vid00000001", language="en-GB", timestamps=False
        )
        assert english["language"] == "en" and english["transcript"].startswith("Hello and welcome to")
        assert "No captions" in await call_error(client, "get_transcript", video_id="vid00000009")
        assert "No captions in 'de'" in await call_error(
            client, "get_transcript", video_id="vid00000001", language="de"
        )
    async with make_client(FakeYouTubeAPI()) as client:
        assert "auth --comments" in await call_error(client, "get_transcript", video_id="vid00000001")


def test_parse_srt_tolerates_odd_files() -> None:
    assert parse_srt("") == [] and parse_srt("not a subtitle file") == []
    assert parse_srt("00:00:01.5 --> 00:00:02.0\nno number\nline two") == [(1.5, "no number line two")]


async def test_all_replies_and_comment_files(make_client: Callable[..., Client]) -> None:
    async with make_client(FakeYouTubeAPI(granted=FULL_ACCESS)) as client:
        result = await call(
            client, "list_comments", video_id="vid00000001", limit=3, all_replies=True, save_to="c.csv"
        )
        assert [r["text"] for r in result["comments"][2]["replies"]] == ["Reply 0", "Reply 1"]
        rows = read_csv(Path(result["saved_to"]))
        replies = [row for row in rows if row["type"] == "reply"]
        assert len(rows) == 3 + len(replies) and replies[-1]["parent_comment_id"] == "comment2"
        none = await call(client, "list_comments", published_after="2026-11-05")
        assert none["count"] == 0
        assert "save_to" in await call_error(client, "list_comments", limit=1000)
        assert "video_id" in await call_error(client, "list_comments", order="relevance")


async def test_impressions_for_one_video(client: Client) -> None:
    everything = await call(client, "get_impressions", group_by="day", period="last_7_days")
    one = await call(client, "get_impressions", group_by="day", period="last_7_days", video_id="vid00000003")
    assert len(one["rows"]) == 7 and one["rows"][0]["impressions"] < everything["rows"][0]["impressions"]


def test_impressions_are_kept_after_youtube_deletes_the_reports(ctx: AppContext, fake_api: Any) -> None:
    week = DateRange(date(2026, 11, 1), date(2026, 11, 7), "test")
    before, missing = load_reach_rows(ctx, "job-reach-1", week)
    assert before and not missing
    original = fake_api.reporting

    def expired(resource: str, method: str, **params: Any) -> dict[str, Any]:
        response = original(resource, method, **params)
        if resource == "jobs.reports":
            response["reports"] = [r for r in response["reports"] if r["id"] >= "r20261105"]
        return response

    fake_api.reporting = expired
    after, missing = load_reach_rows(ctx, "job-reach-1", week)
    assert not missing
    assert sorted(map(str, after)) == sorted(map(str, before))


async def test_summaries_warn_about_view_counting_changes(client: Client) -> None:
    # The previous 90 days contain 2026-08-24, the current ones don't: still a skewed comparison.
    summary = await call(client, "get_performance_summary", period="last_28_days")
    assert not any("counts views" in note for note in summary["notes"])
    skewed = await call(client, "get_performance_summary", start_date="2026-09-01", end_date="2026-09-30")
    assert any("2026-08-24" in note for note in skewed["notes"])
    trend = await call(client, "get_metrics_over_time", period="last_90_days")
    assert any("2026-08-24" in note for note in trend["notes"])


# ------------------------------------------------------------------------------- dataset export


async def test_export_writes_everything(make_client: Callable[..., Client], tmp_path: Path) -> None:
    api = FakeYouTubeAPI(granted=FULL_ACCESS, video_count=14)
    arguments = {"folder": "handover", "timezone": "Europe/Paris", "include_revenue": True}
    async with make_client(api) as client:
        result = await call(client, "export_channel_dataset", **arguments)
        assert result["status"] == "complete", result
        assert result["unavailable"] == {} and result["issues"] == []
        folder = Path(result["folder"])
        assert folder == (tmp_path / "out" / "handover").resolve()

        videos = {row["video_id"]: row for row in read_csv(folder / "videos.csv")}
        assert len(videos) == 14
        card = videos["vid00000010"]
        assert (
            card["published_weekday"] == "Wednesday" and card["published_hour"] == "18"
        )  # 16:00 UTC, summer time
        assert float(card["views_first_28_days"]) > float(card["views_first_7_days"]) > 0
        assert card["top_traffic_source"] and float(card["impressions_recorded"]) > 0
        assert float(card["estimated_revenue"]) > 0 and card["comments_by_channel_owner"] != "0"

        daily = [r for r in read_csv(folder / "video_daily.csv") if r["video_id"] == "vid00000010"]
        assert daily[0]["days_since_publish"] == "0" and daily[-1]["date"] == "2026-11-08"
        assert sum(float(r["shares"]) for r in daily) == float(card["shares"])
        assert {r["breakdown"] for r in read_csv(folder / "video_audience.csv")} == set(
            dataset.AUDIENCE_BREAKDOWNS
        )
        comments = read_csv(folder / "comments.csv")
        assert {r["type"] for r in comments} == {"comment", "reply"}
        assert all(r["hours_since_publish"] for r in comments)
        channel = read_csv(folder / "channel_daily.csv")
        assert channel[0]["date"] == "2019-03-02" and int(channel[-1]["total_subscribers"]) > 0

        guide = (folder / "README.md").read_text(encoding="utf-8")
        written = {p.name for p in folder.iterdir() if p.suffix == ".csv"}
        assert all(f"`{name}`" in guide for name in written) and "Hype" in guide
        assert written == {name for name in dataset.FILE_GUIDE if name.endswith(".csv")}
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["files"]["videos.csv"] == 14

        # A second run reuses everything collected per video.
        api.calls.clear()
        again = await call(client, "export_channel_dataset", **arguments)
        assert again["status"] == "complete" and again["files"] == result["files"]
        per_video = [c for c in api.calls if "video==" in str(c[1].get("filters")) or "Threads" in c[0]]
        assert per_video == []


async def test_export_without_comment_permission(client: Client) -> None:
    result = await call(client, "export_channel_dataset")
    assert result["status"] == "complete" and "auth --comments" in result["unavailable"]["comments"]
    folder = Path(result["folder"])
    assert not (folder / "comments.csv").exists()
    guide = (folder / "README.md").read_text(encoding="utf-8")
    assert "## Missing from this export" in guide and "auth --comments" in guide
    # The agent must raise it with the user instead of quietly analysing without feedback.
    assert "Tell the user that comments are missing" in result["next_step"]
    assert "authenticate(include_comments=true)" in result["next_step"]


@pytest.mark.parametrize(
    ("stored", "arguments", "asks_for_comments"),
    [
        (None, {}, False),
        ([YOUTUBE_READONLY], {}, False),
        ([YOUTUBE_READONLY, MANAGE], {}, True),  # signing in again keeps the permission
        ([YOUTUBE_READONLY, MANAGE], {"include_comments": False}, False),
        ([YOUTUBE_READONLY], {"include_comments": True}, True),
        ("damaged", {}, False),
    ],
)
async def test_signing_in_from_the_chat(
    make_client: Callable[..., Client],
    settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    stored: Any,
    arguments: dict[str, Any],
    asks_for_comments: bool,
) -> None:
    requested: list[str] = []

    class FakeFlow:
        finished = False

        def __init__(self, config: Any, scopes: list[str], **kwargs: Any) -> None:
            requested.extend(scopes)

        def start(self, *, open_browser: bool) -> str:
            return "https://accounts.google.com/fake"

    monkeypatch.setattr(account, "LoopbackOAuthFlow", FakeFlow)
    monkeypatch.setattr(account, "load_client_config", lambda settings: {})
    if stored == "damaged":
        settings.token_file.parent.mkdir(parents=True)
        settings.token_file.write_text("{oops", encoding="utf-8")
    elif stored:
        credentials = Credentials(token="t", refresh_token="r", client_id="c", client_secret="s")
        TokenStore(settings.token_file).save(credentials, stored)
    async with make_client() as client:
        assert (await call(client, "authenticate", **arguments))["status"] == "waiting_for_user"
    assert (MANAGE in requested) is asks_for_comments


async def test_export_resumes_after_the_quota_runs_out(make_client: Callable[..., Client]) -> None:
    api = FakeYouTubeAPI(granted=FULL_ACCESS, video_count=12, comment_calls_allowed=5)
    async with make_client(api) as client:
        first = await call(client, "export_channel_dataset", sections=["comments"])
        assert first["status"] == "partial" and "midnight Pacific" in first["next_step"]
        assert "comments for 7 videos" in first["next_step"]
        collected = first["files"]["comments.csv"]
        # The quota error stops the remaining videos instead of failing once for each.
        assert len([c for c in api.calls if c[0] == "data.commentThreads.list"]) < 12
        api.comment_calls_allowed = None
        api.calls.clear()
        second = await call(client, "export_channel_dataset", sections=["comments"])
        assert second["status"] == "complete" and second["files"]["comments.csv"] > collected
        assert len([c for c in api.calls if c[0] == "data.commentThreads.list"]) == 7


async def test_export_of_one_section_keeps_the_others(make_client: Callable[..., Client]) -> None:
    api = FakeYouTubeAPI(granted=FULL_ACCESS, video_count=12)
    async with make_client(api) as client:
        full = await call(client, "export_channel_dataset")
        batch = {"sections": ["transcripts"], "max_transcripts": 8}
        first = await call(client, "export_channel_dataset", **batch)
        assert first["status"] == "partial" and "transcripts for 4 videos" in first["next_step"]
        second = await call(client, "export_channel_dataset", **batch)
        assert second["status"] == "complete"
        assert second["files"] == {**full["files"], "transcripts/": 11}  # vid00000009 has no captions
        folder = Path(second["folder"])
        assert len(list((folder / "transcripts").glob("*.txt"))) == 11
        rows = read_csv(folder / "videos.csv")
        assert all(row["top_traffic_source"] for row in rows if row["days_of_data"])
        assert (folder / "impressions_daily.csv").exists() and (folder / "channel_daily.csv").exists()


async def test_export_reports_failures_and_keeps_going(make_client: Callable[..., Client]) -> None:
    api = FakeYouTubeAPI(video_count=6)
    original = api.analytics

    def flaky(**params: Any) -> dict[str, Any]:
        if "elapsedVideoTimeRatio" in str(params.get("dimensions")) and "vid00000003" in params["filters"]:
            raise YouTubeAPIError("YouTube Analytics API error 500: Backend error\nTry later", status=500)
        return original(**params)

    api.analytics = flaky  # type: ignore[method-assign]
    async with make_client(api) as client:
        result = await call(client, "export_channel_dataset", sections=["retention"])
        assert result["status"] == "partial" and "retention for 1 videos" in result["next_step"]
        assert result["issues"] == [
            {
                "section": "retention",
                "video_id": "vid00000003",
                "error": "YouTube Analytics API error 500: Backend error",
            }
        ]
        assert result["files"]["video_retention.csv"] == 4 * 100


async def test_export_keeps_the_audience_reports_that_work(make_client: Callable[..., Client]) -> None:
    api = FakeYouTubeAPI(video_count=4)
    original = api.analytics

    def no_devices(**params: Any) -> dict[str, Any]:
        if params.get("dimensions") == "deviceType":
            raise YouTubeAPIError("YouTube Analytics API error 400: not supported", status=400)
        return original(**params)

    api.analytics = no_devices  # type: ignore[method-assign]
    async with make_client(api) as client:
        result = await call(client, "export_channel_dataset", sections=["audience"])
        breakdowns = {r["breakdown"] for r in read_csv(Path(result["folder"]) / "video_audience.csv")}
        assert breakdowns == {"age_gender", "country", "subscribed_status"}
        assert {issue["section"] for issue in result["issues"]} == {"audience (device)"}


def test_map_concurrently_keeps_order_and_raises() -> None:
    assert map_concurrently(lambda n: n * n, list(range(50))) == [n * n for n in range(50)]
    assert map_concurrently(str, []) == []
    seen: list[int] = []

    def fail_early(n: int) -> None:
        seen.append(n)
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        map_concurrently(fail_early, list(range(1000)))
    assert len(seen) < 100


def test_server_exits_while_an_export_is_running(tmp_path: Path) -> None:
    script = """
import sys, time
from pathlib import Path
from tests.fakes import FakeYouTubeAPI
from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.context import AppContext
from youtube_studio_mcp.tools.dataset import Export, ExportJob, ExportOptions
api = FakeYouTubeAPI()
original = api.analytics
api.analytics = lambda **params: (time.sleep(0.3), original(**params))[1]
out = Path(sys.argv[1])
job = ExportJob(Export(AppContext(Settings(config_dir=out / "c", output_dir=out), api), ExportOptions(out / "d")))
while not job.export.total:
    time.sleep(0.01)
print("exiting")
"""
    (tmp_path / "d").mkdir()
    done = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], timeout=15, capture_output=True, text=True
    )
    assert done.returncode == 0 and "exiting" in done.stdout, done.stderr


def test_export_command(
    settings: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_settings", lambda args: settings)
    monkeypatch.setattr(
        "youtube_studio_mcp.youtube.GoogleYouTubeClient", lambda settings: FakeYouTubeAPI(video_count=5)
    )
    monkeypatch.setenv("YOUTUBE_STUDIO_MCP_TIMEZONE", "America/New_York")
    assert cli.main(["export", "--out", "data", "--published-after", "2026-10-30"]) == 0
    printed = capsys.readouterr().out
    assert "Export complete: 3 videos" in printed and "not included: comments" in printed
    rows = read_csv(settings.output_dir / "data" / "videos.csv")
    assert rows[0]["published_local"] == "2026-11-09T11:00-05:00"
    assert cli.main(["export", "--timezone", "Mars/Olympus"]) == 1


async def test_export_runs_in_the_background(
    make_client: Callable[..., Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dataset, "MAX_WAIT_SECONDS", 0.05)
    api = FakeYouTubeAPI(video_count=8)
    original = api.analytics

    def slow(**params: Any) -> dict[str, Any]:
        time.sleep(0.02)
        return original(**params)

    api.analytics = slow  # type: ignore[method-assign]
    async with make_client(api) as client:
        result = await call(client, "export_channel_dataset", sections=["traffic"])
        assert result["status"] == "running" and "again" in result["next_step"]
        assert "still running" in await call_error(client, "export_channel_dataset", folder="elsewhere")
        for _ in range(200):
            if result["status"] != "running":
                break
            result = await call(client, "export_channel_dataset", sections=["traffic"])
        assert result["status"] == "complete" and result["video_count"] == 8


async def test_export_failure_is_reported(make_client: Callable[..., Client], settings: Any) -> None:
    async with make_client(FakeYouTubeAPI(signed_in=False)) as client:
        assert "youtube-studio-mcp auth" in await call_error(client, "export_channel_dataset")
    async with make_client(FakeYouTubeAPI()) as client:
        message = await call_error(client, "export_channel_dataset", folder=str(settings.config_dir / "x"))
        assert "credentials directory" in message


async def test_export_recovers_from_a_damaged_cache(make_client: Callable[..., Client]) -> None:
    async with make_client(FakeYouTubeAPI(video_count=4)) as client:
        result = await call(client, "export_channel_dataset", sections=["traffic"])
        for path in (Path(result["folder"]) / ".cache").iterdir():
            path.write_text("{oops", encoding="utf-8")
        os.remove(Path(result["folder"]) / "manifest.json")
        again = await call(client, "export_channel_dataset", sections=["traffic"])
        assert again["status"] == "complete" and again["files"] == result["files"]


def test_comments_survive_a_mid_video_quota_stop(tmp_path: Path) -> None:
    """Pages fetched before the quota ran out are kept, and the video is retried next run.

    Before: `list(iter_threads(...))` meant one failing page threw away every page already
    paid for, so a channel with busy videos could never finish an export.
    """
    from youtube_studio_mcp.config import Settings
    from youtube_studio_mcp.context import AppContext
    from youtube_studio_mcp.tools.dataset import Export, ExportOptions
    from youtube_studio_mcp.youtube import YouTubeAPIError

    api = FakeYouTubeAPI()
    out = tmp_path / "out"
    out.mkdir()
    export = Export(
        AppContext(Settings(config_dir=tmp_path / "c", output_dir=out), api), ExportOptions(out / "d")
    )
    video = next(iter(export.ctx.api.videos))  # type: ignore[attr-defined]
    video_id = video["id"] if isinstance(video, dict) else str(video)

    pages = iter([{"id": "c1"}, {"id": "c2"}])

    def fake_iter_threads(*_args: Any, **_kwargs: Any) -> Any:
        yield next(pages)
        yield next(pages)
        raise YouTubeAPIError("quota", status=403, reasons=["quotaExceeded"])

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("youtube_studio_mcp.tools.dataset.iter_threads", fake_iter_threads)
    monkeypatch.setattr(
        "youtube_studio_mcp.tools.dataset.flatten_threads", lambda threads, _published: list(threads)
    )
    try:
        rows = export._comments(type("V", (), {"video_id": video_id, "published": None})())
    finally:
        monkeypatch.undo()

    assert len(rows) == 2, "pages fetched before the quota error must be kept"
    assert video_id in export._partial, "the video must be marked for another pass"
    export.as_of = date(2026, 12, 31)
    fresh = {"as_of": "2026-12-31", "revenue": False, "data": [], "partial": True}
    assert export._is_fresh("comments", fresh) is False, "a partial entry must never look fresh"
    assert export._is_fresh("comments", {**fresh, "partial": False}) is True
