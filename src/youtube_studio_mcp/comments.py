"""Reading comment threads and replies (YouTube Data API v3)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime
from typing import Any, Literal

from youtube_studio_mcp.youtube import YouTubeAPI, to_int

Replies = Literal["none", "some", "all"]


def _comment(comment: dict[str, Any], channel_id: str) -> dict[str, Any]:
    snippet = comment.get("snippet") or {}
    author_channel = (snippet.get("authorChannelId") or {}).get("value")
    return {
        "comment_id": comment.get("id"),
        "author": snippet.get("authorDisplayName"),
        "author_channel_id": author_channel,
        "author_is_channel_owner": author_channel == channel_id,
        "text": snippet.get("textDisplay") or snippet.get("textOriginal"),
        "likes": to_int(snippet.get("likeCount")),
        "published_at": snippet.get("publishedAt"),
        "edited": snippet.get("updatedAt") not in (None, snippet.get("publishedAt")),
    }


def _all_replies(api: YouTubeAPI, parent_id: str, channel_id: str) -> list[dict[str, Any]]:
    """Every reply to a top-level comment (threads only embed up to 5)."""
    replies: list[dict[str, Any]] = []
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {
            "part": "snippet",
            "parentId": parent_id,
            "maxResults": 100,
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token
        response = api.data("comments", "list", **params)
        replies.extend(_comment(item, channel_id) for item in response.get("items") or [])
        page_token = response.get("nextPageToken")
        if not page_token:
            return replies


def _day(thread: dict[str, Any]) -> date | None:
    raw = thread.get("published_at")
    return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).date() if raw else None


def iter_threads(
    api: YouTubeAPI,
    *,
    channel_id: str,
    video_id: str | None = None,
    order: str = "time",
    search_terms: str | None = None,
    moderation_status: str = "published",
    replies: Replies = "none",
    published_after: date | None = None,
    published_before: date | None = None,
) -> Iterator[dict[str, Any]]:
    """Comment threads for the channel or one video, one page (1 quota unit) at a time.

    ``replies="all"`` costs at least one more unit for every thread with more than 5 replies.
    """
    page_token: str | None = None
    while True:
        params: dict[str, Any] = {
            "part": "snippet" if replies == "none" else "snippet,replies",
            "maxResults": 100,
            "order": order,
            "textFormat": "plainText",
            "moderationStatus": moderation_status,
        }
        if video_id:
            params["videoId"] = video_id
        else:
            params["allThreadsRelatedToChannelId"] = channel_id
        if search_terms:
            params["searchTerms"] = search_terms
        if page_token:
            params["pageToken"] = page_token
        response = api.data("commentThreads", "list", **params)
        days: list[date | None] = []
        for item in response.get("items") or []:
            snippet = item.get("snippet") or {}
            top = _comment(snippet.get("topLevelComment") or {}, channel_id)
            thread: dict[str, Any] = {
                "video_id": snippet.get("videoId"),
                **top,
                "reply_count": to_int(snippet.get("totalReplyCount")),
            }
            day = _day(thread)
            days.append(day)
            if (published_after and day and day < published_after) or (
                published_before and day and day > published_before
            ):
                continue
            if replies != "none":
                embedded = (item.get("replies") or {}).get("comments") or []
                if replies == "all" and (thread["reply_count"] or 0) > len(embedded):
                    thread["replies"] = _all_replies(api, str(thread["comment_id"]), channel_id)
                else:
                    thread["replies"] = [_comment(reply, channel_id) for reply in embedded[:5]]
            yield thread
        page_token = response.get("nextPageToken")
        # Newest first: once a whole page is older than the start date, the rest is too.
        past_start = published_after and days and all(day and day < published_after for day in days)
        if not page_token or (order == "time" and past_start):
            return


def flatten_threads(threads: list[dict[str, Any]], published: datetime | None = None) -> list[dict[str, Any]]:
    """One row per comment or reply, for CSV files. ``published`` adds hours_since_publish."""
    rows: list[dict[str, Any]] = []
    for thread in threads:
        top = {k: v for k, v in thread.items() if k != "replies"}
        rows.append({**top, "type": "comment", "parent_comment_id": None})
        for reply in thread.get("replies") or []:
            rows.append(
                {
                    "video_id": thread.get("video_id"),
                    **reply,
                    "reply_count": None,
                    "type": "reply",
                    "parent_comment_id": thread.get("comment_id"),
                }
            )
    if published:
        for row in rows:
            if row.get("published_at"):
                moment = datetime.fromisoformat(str(row["published_at"]).replace("Z", "+00:00"))
                row["hours_since_publish"] = round((moment - published).total_seconds() / 3600, 1)
    return rows
