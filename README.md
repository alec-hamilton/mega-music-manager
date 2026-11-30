# Mega Music Manager

A personal tool that watches YouTube playlists for wanted music, works out exactly which record each video is, finds a good copy on Soulseek and, once the user approves it on a small local review page, downloads, encodes, tags and files it into Apple Music.

Collecting music in YouTube playlists is easy. Getting it into a library that plays on DJ equipment is slow and manual: working out what each video really is (often a single track from an EP that's barely catalogued), finding a decent copy, converting it, tagging it and filing it. This tool does all of that except the decision about what to download.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/review-dark.png">
  <img src="docs/images/review-light.png" alt="The Review page with two Proposals. Each shows the video, the Release it was matched to on Discogs, and Soulseek Candidates ranked by format. The first is expanded to show a FLAC folder's files checked against the Release's tracklist.">
</picture>

<sub>The Review page, shown with made-up music.</sub>

## How it works

```mermaid
flowchart LR
    YT[YouTube playlists] -->|yt-dlp| S[Snapshot]
    S --> Y[Sync]
    Y -->|title + description| G[Gemini: structured guess]
    G --> D[Discogs: Release and tracklist]
    D --> O{Already in the Library?}
    O -->|no| Q[Soulseek search via Sockseek]
    Q --> P[Proposal with ranked Candidates]
    P --> R[Review page]
    R -->|approve| W[Download worker]
    W -->|ffmpeg + mutagen| M[Apple Music + Mirrored Playlist]
```

1. **Snapshot** (`mmm snapshot`, or daily via launchd): reads every watched playlist and records new videos. It also notices videos that were taken down, so they keep their place in the Library.
2. **Sync** (`mmm sync`): for each new video, a small LLM turns the title and description into a structured guess (artist, track, release, label, catalogue number), which is matched to a Release on Discogs. If Discogs doesn't list it yet, the tracklist comes from an uploader's Soulseek folder instead ([ADR 0004](docs/adr/0004-tracklist-from-discogs-else-the-uploaders-folder.md)). Tracks already in the Library are skipped or flagged *Possibly Owned*. Everything else is searched for on Soulseek and becomes a **Proposal**: the Track or its whole Release, with Candidates ranked by format, bitrate and whether their lengths match the tracklist.
3. **Review** (`mmm review`): a local web page (FastAPI, Jinja and htmx) to approve, reject, snooze, switch between Track and Release, choose a different Candidate, or correct the Identification by pasting a Discogs link.
4. **Download**: a background worker fetches each approved Proposal. It falls back to the next Candidate when an uploader refuses or stalls, encodes lossless files to MP3 320 ([ADR 0001](docs/adr/0001-mp3-320-library-originals-deleted.md)), tags them from the tracklist, imports them into Music through its scripting interface, and adds them to a playlist that mirrors the YouTube one.

The domain language is defined in [GLOSSARY.md](GLOSSARY.md), and the decisions behind the design are in [docs/adr/](docs/adr/).

## Design notes

- **Core and thin adapters.** Each part of the outside world (YouTube, Gemini, Discogs, Soulseek, the Music app, the clock) sits behind a small interface, wired together in [`app.py`](src/mega_music_manager/app.py). Tests swap every one for a fake.
- **Scenario tests, not unit tests.** [`tests/test_scenarios.py`](tests/test_scenarios.py) drives the real CLI commands, the Review page (through FastAPI's test client, read with BeautifulSoup) and the download worker end to end. Each test tells one story from the spec, such as "a failed uploader is replaced by the next Candidate" or "a taken-down Track keeps its place in its Mirrored Playlist".
- **Polite to every service it uses.** Soulseek searches stay inside a rate window, since breaching it earns a 30-minute ban. Discogs calls respect its per-minute limit. Once Gemini's free-tier daily quota is used up, a Sync stops asking it and leaves the rest for the next run ([ADR 0003](docs/adr/0003-title-reader-on-gemini-free-tier.md)).
- **Never destructive.** The tool never deletes anything from the Library. Downloaded files are kept until Music reports its own copy, and any unexpected failure stops that item and keeps its files, with a warning on the Review page.
- **One state database.** SQLite in WAL mode with forward-only migrations, shared by the scheduled Snapshot, Sync and the Review server.

## Running it

It runs on macOS only, because it drives the Music app through `osascript` and schedules itself with launchd. You'll need:

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- [ffmpeg](https://ffmpeg.org/)
- [Sockseek](https://github.com/fiso64/sockseek) and a Soulseek account just for it, separate from your everyday client's ([ADR 0002](docs/adr/0002-own-source-readers-sockseek-only-for-soulseek.md))
- A Gemini API key ([aistudio.google.com](https://aistudio.google.com)); the free tier is enough
- Optionally, a Discogs personal access token, which raises Discogs' rate limit

```bash
cp .env.example .env                  # secrets
cp config.example.toml config.toml    # playlists, format rules, schedule
uv sync
```

| Command | What it does |
| --- | --- |
| `uv run mmm sync` | Take a Snapshot, then identify, search and produce Proposals |
| `uv run mmm review` | Serve the Review page and download what's approved there |
| `uv run mmm snapshot` | Only record new videos; never searches or downloads |
| `uv run mmm schedule` | Take a Snapshot every day in the background (`--remove` stops it) |

To run the tests and the type checker:

```bash
uv run pytest
uv run pyright
```

## Status

YouTube playlists work end to end. A Bandcamp wishlist as a second source is designed but not built yet.

## Intended use

This is a personal project, shared as an example of how I build software. It automates searching and downloading on Soulseek, a peer-to-peer network, and whether you may download a given recording depends on the recording and on where you live. Use it only for music you have the right to download, and where an artist sells their music, buy it.

It isn't affiliated with Soulseek, Sockseek, Discogs, Google or Apple.

## License

[MIT](LICENSE)
