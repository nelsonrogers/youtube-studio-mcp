# Deep channel analysis

How to give your AI agent everything YouTube knows about your channel, so it can work out what works,
what doesn't, and why.

## 1. Set up (once)

1. Install and connect the server: see the [README](../README.md#quick-start). If it's already installed,
   update it with `uv tool upgrade youtube-studio-mcp`.
2. Sign in **with the account that owns the channel**, including the permission for comments and
   transcripts:

   ```bash
   youtube-studio-mcp auth --comments
   ```

   Your agent can also do this from the chat: ask it to *"sign me in to YouTube including comments"*. It
   opens the same Google page in your browser.

   Google calls this permission "manage your YouTube account" because it has no read-only version. The
   editing tools stay off unless you switch them on separately.
3. Check that everything works on your channel:

   ```bash
   youtube-studio-mcp check
   ```

Sign in early, even if you'll do the analysis later: YouTube only provides impressions and click-through
rates from 30 days before the first sign-in.

## 2. Get the data

Ask your agent: *"Export my whole channel with export_channel_dataset, timezone Europe/Paris."* Or run it
yourself, which is easier to follow for big channels:

```bash
youtube-studio-mcp export --timezone Europe/Paris
```

Use the timezone where most of your viewers live. The files go to
`Documents/youtube-studio-mcp/channel-dataset`. If the export stops (computer closed, YouTube's daily limit
reached), run it again: it continues where it stopped.

If your AI app can't read files on your computer, attach the files to the chat. Start with `README.md` and
`videos.csv`.

| Your question | Where the answer is |
|---|---|
| When was it posted: date, weekday, hour, time of year? | `videos.csv`: `published_*`, `days_since_previous_upload` |
| How did it do compared with my other videos? | `videos.csv`: `first_7_days_vs_typical` (1.0 = typical for you) |
| Did the views come at the start, or later? | `videos.csv`: `trajectory`, `peak_date`, `days_to_50pct_of_views` |
| How did views, likes, shares, comments and subscribers evolve? | `video_daily.csv`: every video, every day |
| How did people find it? What did they search for? | `video_traffic_sources.csv`, `video_search_terms.csv` |
| Who watched? | `video_audience.csv`: age, gender, country, device, subscribed or not |
| Where did they stop watching? | `video_retention.csv` |
| What did they say, and when? | `comments.csv`: every comment and reply with its exact time |
| Did the title and thumbnail work? | `impressions_daily.csv`: impressions and click-through rate |
| What was said in the video? | `transcripts/` (see below) |
| How did the whole channel evolve? | `channel_daily.csv` and the two files next to it |

**Transcripts** are optional because each costs 250 of YouTube's 10,000 free units a day. Add
`--transcripts` to fetch the 30 newest, and repeat on the following days for older videos.

**Revenue** is left out unless you ask for it (`--include-revenue`).

## 3. Analyse

Use the `channel_deep_analysis` prompt in your AI app, or paste something like this:

> Read README.md and videos.csv in the channel-dataset folder, then do an in-depth analysis of my channel:
> what works, what doesn't, and why. Look at topics, titles, length, publish day, hour and time of year,
> how views evolved, where viewers drop off, and what the comments say. For the best and worst launches and
> for every late spike, search the web for what was in the news that week about the video's topic. Tell me
> how many videos each finding is based on and how sure you are.

Then go deeper on single videos: *"Tell me the full story of this video"* uses `get_video_history`,
`get_audience_retention`, `list_comments` and `get_transcript`.

## What to watch out for

- **YouTube changed how it counts views**: Shorts on 31 March 2025, long videos and live streams on
  24 August 2026, and several people watching one TV on 16 November 2026. Views went up on those dates
  without more people watching. Use the `comparable_views` columns, which count the same way on every date.
- **Compare videos at the same age.** An older video had more time to collect views; use the first 7 or 28
  days.
- **Coincidence isn't cause.** A news event in the same week may have nothing to do with a video's results.
  Look for the pattern in several videos, and in the traffic sources and search terms.

## What YouTube doesn't provide

These have no API, so no tool can fetch them. Look them up in YouTube Studio:

- **Hype**: hype counts, points and leaderboard positions
- Views per hour, including Studio's realtime card
- "When your viewers are on YouTube"
- Unique, new and returning viewers
- Impressions and click-through rates from before the reports were switched on
- Community posts

## Keep it up to date

Run the export again at least once a month. It refreshes the numbers, and it keeps your impressions history,
because YouTube deletes those reports after 60 days. The files contain your viewers' names and comments:
don't publish or share them.
