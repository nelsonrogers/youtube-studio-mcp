"""Transcripts of the channel's own videos, from their caption tracks (YouTube Data API v3).

Costs 250 quota units per video (50 to list the tracks, 200 to download one) out of the default
10,000 a day.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any

from youtube_studio_mcp.youtube import YouTubeAPI

TRANSCRIPT_QUOTA_COST = 250
_TIME_RE = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->")
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Transcript:
    language: str
    auto_generated: bool
    segments: list[tuple[float, str]]  # (start second, text)
    available_languages: list[str]

    def text(self, *, timestamps: bool = True, every_seconds: int = 30) -> str:
        """Paragraphs of about ``every_seconds``, each starting with an ``[m:ss]`` marker."""
        if not timestamps:
            return " ".join(text for _, text in self.segments)
        paragraphs: list[tuple[float, list[str]]] = []
        for start, text in self.segments:
            if not paragraphs or start - paragraphs[-1][0] >= every_seconds:
                paragraphs.append((start, []))
            paragraphs[-1][1].append(text)
        return "\n".join(f"[{_clock(start)}] {' '.join(texts)}" for start, texts in paragraphs)


def _clock(seconds: float) -> str:
    total = int(seconds)
    hours, minutes, secs = total // 3600, total % 3600 // 60, total % 60
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def parse_srt(content: str) -> list[tuple[float, str]]:
    """``(start second, text)`` for each non-empty SubRip cue."""
    segments: list[tuple[float, str]] = []
    for block in re.split(r"\n\s*\n", content.replace("\r\n", "\n").lstrip("\ufeff")):
        lines = block.strip().split("\n")
        timing = next((i for i, line in enumerate(lines) if _TIME_RE.match(line.strip())), None)
        if timing is None:
            continue
        match = _TIME_RE.match(lines[timing].strip())
        assert match is not None
        hours, minutes, seconds, fraction = match.groups()
        start = int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(fraction.ljust(3, "0")) / 1000
        text = html.unescape(_TAG_RE.sub("", " ".join(line.strip() for line in lines[timing + 1 :]))).strip()
        if text:
            segments.append((start, text))
    return segments


def _pick_track(tracks: list[dict[str, Any]], language: str | None) -> dict[str, Any] | None:
    """The best track: the requested language, preferring hand-made over auto-generated captions."""
    if language:
        wanted = language.lower().split("-")[0]
        tracks = [t for t in tracks if str(t["snippet"].get("language", "")).lower().split("-")[0] == wanted]
    if not tracks:
        return None
    # Without a requested language, the auto-generated track tells which language is spoken.
    spoken = next(
        (t["snippet"].get("language") for t in tracks if str(t["snippet"].get("trackKind")).upper() == "ASR"),
        None,
    )

    def rank(track: dict[str, Any]) -> tuple[bool, bool]:
        snippet = track["snippet"]
        spoken_base = str(spoken).split("-")[0]
        other_language = spoken is not None and str(snippet.get("language")).split("-")[0] != spoken_base
        return other_language, str(snippet.get("trackKind")).upper() == "ASR"

    return min(tracks, key=rank)


def fetch_transcript(api: YouTubeAPI, video_id: str, language: str | None = None) -> Transcript | None:
    """The video's transcript, or None when it has no usable captions (in ``language``)."""
    response = api.data("captions", "list", part="snippet", videoId=video_id)
    tracks = [
        item
        for item in response.get("items") or []
        if (item.get("snippet") or {}).get("status", "serving") == "serving"
    ]
    track = _pick_track(tracks, language)
    if track is None:
        return None
    content = api.download_caption(str(track["id"]), "srt").decode("utf-8", errors="replace")
    return Transcript(
        language=str(track["snippet"].get("language") or ""),
        auto_generated=str(track["snippet"].get("trackKind")).upper() == "ASR",
        segments=parse_srt(content),
        available_languages=sorted({str(t["snippet"].get("language")) for t in tracks}),
    )
