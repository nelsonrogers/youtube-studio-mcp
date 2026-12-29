"""Reusable prompt templates (shown as slash commands / prompt pickers in MCP clients)."""

from __future__ import annotations

from typing import Annotated

from mcp.server import MCPServer
from pydantic import Field


def register(mcp: MCPServer) -> None:
    @mcp.prompt(title="Channel check-up")
    def channel_checkup(
        period: Annotated[
            str, Field(description="e.g. last_28_days, last_90_days, last_month")
        ] = "last_28_days",
    ) -> str:
        """Review how the channel performed in a period and suggest what to do next."""
        return (
            f"Give me a YouTube channel check-up for {period}.\n"
            "1. get_performance_summary for the period (compare with the previous period).\n"
            "2. get_top_videos (by views, and by subscribersGained) and get_traffic_sources.\n"
            "3. get_audience_breakdown for content_type and subscribed_status.\n"
            "Then write a short report: what went up or down and why (point to specific videos and "
            "sources), what's working, and 3 concrete, data-backed ideas for the next uploads. "
            "Quote exact numbers and the date range, and say when data is too thin to conclude."
        )

    @mcp.prompt(title="Refresh media kit")
    def media_kit_refresh(
        output_folder: Annotated[
            str, Field(description="Folder for the JSON snapshot and charts")
        ] = "media-kit",
        brand_colors: Annotated[str, Field(description="Comma-separated hex colours, optional")] = "",
    ) -> str:
        """Collect fresh media-kit numbers and render the standard charts."""
        colors = f" Use these brand colours in order: {brand_colors}." if brand_colors else ""
        return (
            "Update my media kit with fresh YouTube data.\n"
            f"1. Call get_media_kit_data with save_to='{output_folder}/media-kit-data.json'.\n"
            "2. With create_chart, render into the same folder (PNG, plus extra_formats=['svg']):\n"
            "   - monthly views (line) and total subscribers (line) from monthly_trend\n"
            "   - audience age (bar, value_format='percent', highlight the largest group)\n"
            "   - gender split (donut, percent) and top countries (horizontal_bar)\n"
            "   - Shorts vs videos share (donut) if both exist\n"
            f"   Add a source_note with the date range.{colors}\n"
            "3. Summarise the headline numbers (highlights) in a short list I can paste, and mention "
            "anything listed under `unavailable`."
        )

    @mcp.prompt(title="Video deep dive")
    def video_deep_dive(
        video_id: Annotated[str, Field(description="The video to analyse")],
    ) -> str:
        """Explain how one video performed and what to learn from it."""
        return (
            f"Do a deep dive on video {video_id}.\n"
            "Use get_video_history (launch, peak, spikes, sources), get_videos_details, "
            "get_audience_retention and, if it gets search traffic, get_traffic_sources(video_id=..., "
            "source_type='YT_SEARCH'). Compare it with the channel's other videos of the same type "
            "(get_video_scorecards). If comments access is granted, read list_comments and get_transcript "
            "to see what was being said where viewers dropped off. Explain the hook (first 30 "
            "seconds), where viewers drop off and why that might be, which sources drove views, what "
            "caused any later spikes, and give specific suggestions for title, thumbnail, structure and "
            "publish time of the next video."
        )

    @mcp.prompt(title="Deep channel analysis")
    def channel_deep_analysis(
        audience_timezone: Annotated[
            str, Field(description="Where most viewers live, e.g. Europe/Paris; empty = this computer's zone")
        ] = "",
        news_region: Annotated[
            str, Field(description="Country or topic for the news context, e.g. 'France, crafts'")
        ] = "",
    ) -> str:
        """Everything about the channel: what works, what doesn't, when to post and why."""
        zone = f", timezone='{audience_timezone}'" if audience_timezone else ""
        region = f" (focus: {news_region})" if news_region else ""
        return (
            "Do an in-depth analysis of my whole YouTube channel: what works, what doesn't, and why.\n"
            "0. Access: call get_auth_status. If comments_access is false, ask me whether to include "
            "comments and transcripts; if yes, call authenticate(include_comments=true) and wait until I "
            "have finished signing in.\n"
            f"1. Data: call export_channel_dataset(folder='channel-dataset'{zone}) until it is complete, "
            "then read its README.md and videos.csv. If you cannot read files on this computer, use "
            "get_video_scorecards and get_video_history instead.\n"
            "2. What works: compare first_7_days_vs_typical and first_28_days_vs_typical, separately for "
            "Shorts, videos and live streams, by topic, title style, duration, tags, weekday, hour, time of "
            "year and gap since the previous upload. Give the number of videos behind each finding and "
            "don't draw conclusions from fewer than 5.\n"
            "3. Over time: which videos are evergreen, front-loaded or late bloomers; when views peaked; "
            "what the best and worst launches had in common.\n"
            "4. Why: retention curves (and transcripts, if exported) for the hook and drop-offs; traffic "
            "sources and search terms; audience differences between the best and worst videos.\n"
            "5. Feedback: group the comments by theme per video, with counts and short quotes; compare the "
            "sentiment of strong and weak videos; list requests that come back often.\n"
            f"6. Context{region}: for the 10 best and 10 weakest launches, and for every large later spike, "
            "search the web for news, events, holidays and trends in the week of that date that relate to "
            "the video's topic. Say clearly what is a confirmed link, what is a coincidence in time, and "
            "where you found nothing.\n"
            "7. Report: key findings with the numbers behind them, a table of the best and worst videos "
            "with the likely reasons, the best publishing times, and 5-10 concrete recommendations with "
            "how confident you are in each. Correlation is not proof: say what to test next.\n"
            "Compare dates with comparable_views, not views (YouTube changed how it counts views)."
        )

    @mcp.prompt(title="Comment digest")
    def comment_digest(
        video_id: Annotated[str, Field(description="Optional video ID; empty = whole channel")] = "",
    ) -> str:
        """Summarise what the audience is saying in the comments."""
        target = f"on video {video_id}" if video_id else "across the channel"
        return (
            f"Read the latest ~200 comments {target} with list_comments (order='time').\n"
            "Group them into themes (praise, questions, requests/content ideas, criticism, spam), with "
            "counts and 1-2 short representative quotes each. List unanswered questions worth replying "
            "to (with comment IDs) and the top 5 content ideas viewers are asking for."
        )
