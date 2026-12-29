# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- `authenticate` keeps the comments permission when signing in again, instead of silently dropping it.
- Shorts/videos splits returned no data on real channels: the YouTube Analytics API returns (and only
  accepts in filters) camelCase content types like `shorts` and `videoOnDemand`, not the documented
  `SHORTS`/`VIDEO_ON_DEMAND`. Values are now normalised to the documented codes, and filters are translated.
- `get_top_videos` filtered by content type failed (`video` can't be combined with the
  `creatorContentType` dimension); rankings now use a content-type filter instead.
- `get_audience_retention` could miss the launch evening: analytics days are US Pacific, not UTC.
- `list_comments(order='relevance')` without a video now gives a clear message instead of an API error.
- `list_comments` now explains that Google requires the "manage" permission to read comments, instead
  of a raw 403. New `auth --comments` flag (alias of `--write`) and `authenticate(include_comments=...)`.
- `auth` prints the sign-in URL immediately when its output is piped, and always shows Google's
  account/channel chooser.

### Added

- `get_video_scorecards`: compare videos at the same age, with publish weekday/hour, launch windows, launch
  vs the channel's typical launch, trajectory and interaction rates.
- `get_video_history`: one video from publishing until now, with launch windows, peak, later spikes and the
  traffic sources behind them.
- `get_transcript`: transcripts of the channel's own videos from their captions.
- `export_channel_dataset` and `youtube-studio-mcp export`: the whole channel as documented CSV files. Runs in
  the background, resumes after interruptions and quota limits.
- `list_comments`: `all_replies`, `published_after`/`published_before`, and up to 20,000 threads with `save_to`
  (CSV files now have one row per comment or reply).
- `get_impressions`: `video_id` filter. Downloaded reports are now used after YouTube deletes them (60 days).
- `channel_deep_analysis` prompt, `YOUTUBE_STUDIO_MCP_TIMEZONE`, and [docs/deep-analysis.md](docs/deep-analysis.md).
- Warnings when a period or comparison spans one of YouTube's changes to how views are counted.
- `daily_trend.views_other` in the media-kit snapshot (posts, stories, unclassified), the `POSTS` content
  type and the `SHORTS_CONTENT_LINKS` traffic source.
- Setup guide: Branding fields, leaving Data access empty, the "AI-powered agent" checkbox, picking
  the right channel.

## [0.1.0] - 2026-11-11

First release.

### Added

- Local stdio MCP server for the authenticated creator's channel (YouTube Data API v3, YouTube
  Analytics API v2, YouTube Reporting API).
- Browser sign-in that is safe for stdio (`youtube-studio-mcp auth` and the `authenticate` tool):
  loopback OAuth with PKCE, per-profile token storage, actionable error messages.
- Analytics tools: performance summary with period comparison, metrics over time (day/week/month/
  year with exact weighted aggregation and running subscriber totals), top videos with YouTube's
  content type, audience breakdowns (age, gender, geography, devices, subscriber status, Shorts vs
  long-form, playback location, sharing), traffic sources with search terms, audience retention
  with drop-off detection, revenue, and raw `query_analytics`.
- Impressions & CTR (beta) via the Reporting API, with cached daily reports.
- `get_media_kit_data` and `youtube-studio-mcp media-kit`: a versioned media-kit JSON contract
  (schema 1) with daily/monthly trends, per-format performance, impressions funnel and audience.
- `create_chart`: PNG/SVG/PDF charts with a colour-blind-safe palette, brand colours, dark mode and
  transparent backgrounds.
- Content tools: channel overview, videos, playlists, comments (including the review queue).
- Opt-in write tools: update video details (dry-run diff), reply to comments, moderate comments.
- Prompt templates: channel check-up, media-kit refresh, video deep dive, comment digest.
- CLI: `serve`, `auth`, `status`, `check`, `media-kit`, `logout`.
- Setup guides for Claude Desktop, Claude Code, ChatGPT desktop, Cursor and VS Code.
- Fast startup (~1.5 s): the chart engine is loaded on the first chart request.

[Unreleased]: https://github.com/nelsonrogers/youtube-studio-mcp/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/nelsonrogers/youtube-studio-mcp/releases/tag/v0.1.0
