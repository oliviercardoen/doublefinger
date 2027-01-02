# doublefinger

A CLI wrapper around [Crawl4AI](https://github.com/unclecode/crawl4ai) that crawls websites and saves clean Markdown output to disk. It also saves YouTube transcripts as Markdown — one video or a whole playlist — through [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api) and [yt-dlp](https://github.com/yt-dlp/yt-dlp).

## Project Overview

**Purpose:** crawl a website starting from a seed URL, follow internal links matching a glob pattern, and write one Markdown file per page into a structured output directory — without knowing the Crawl4AI API by heart. Repeated crawls of the same site are de-duplicated rather than re-fetched, and directories collected from different entry points can be merged into one.

**Stack:** Python 3.10+, Crawl4AI, argparse (stdlib), tomllib/tomli, asyncio.

**Entry point:** the `doublefinger` command (`doublefinger <command> [options]`), a console script installed by `install.sh`; `python -m doublefinger` is the same.

---

## Architecture & Code Structure

```
doublefinger/                 # repository
├── pyproject.toml            # package metadata, dependencies, `doublefinger` console script
├── config.example.toml      # every setting, with comments
├── install.sh                # the only installer: venv, package, ~/.local/bin link
├── run_tests.sh              # test runner, with the venv's interpreter
├── doublefinger/             # the package
│   ├── __init__.py           # __version__ (single source, read by pyproject.toml)
│   ├── __main__.py           # python -m doublefinger
│   ├── cli.py                # main(): argparse wiring, dispatches to modules
│   ├── crawler.py            # Crawl4AI crawling logic, URL pattern derivation, resumable BFS
│   ├── outputs.py            # URL normalization, output directory naming, page filenames, list command
│   ├── manifest.py           # Per-directory .doublefinger.json manifest (dedup + resume)
│   ├── merge.py              # Merging crawl directories, de-duplication by URL and content
│   ├── youtube.py            # YouTube transcripts (crawl --yt): videos, playlists, track choice, Markdown
│   └── config.py             # Config file load/write (~/.config/doublefinger/config.toml)
└── tests/
    ├── __init__.py
    ├── test_config.py    # Config loading, defaults, tilde expansion, overrides, entry point, version
    ├── test_outputs.py   # URL normalization, directory naming, page filenames, list metadata
    ├── test_manifest.py  # Manifest round-trip, corruption handling, recorded-page checks
    ├── test_merge.py     # Merge de-duplication, filename conflicts, dry run, CLI parsing
    ├── test_crawler.py   # URL pattern derivation, failed page handling, max_pages, resume
    └── test_youtube.py   # Video/playlist URLs, track choice, Markdown, playlists, no duplicates, --yt CLI
```

The project follows the contract for our Python command-line applications
([`apps/SPECS.md`](https://github.com/oliviercardoen/linux/blob/master/apps/SPECS.md)
in the `linux` scripts repository); the gaps left are listed under
[TODO](#todo).

---

## Configuration

Config file: `~/.config/doublefinger/config.toml`

Created automatically with defaults on first run.
[`config.example.toml`](config.example.toml) explains every setting in comments.

| Key | Default | Description |
|-----|---------|-------------|
| `output.base_dir` | `"."` | Root directory for all crawl outputs. `"."` is the directory the command is run from; set a fixed path (e.g. `"~/Downloads"`) to always use the same one |
| `crawl.default_max_pages` | `0` | Max pages per crawl (0 = unlimited) |
| `crawl.default_format` | `"markdown"` | Output format |
| `youtube.pause` | `3.0` | `--yt` with a playlist: average seconds between two videos, varied at random by ±50% |
| `youtube.proxy` | `""` | `--yt`: proxy for every request to YouTube, `http://[user:password@]host:port`. Empty: direct connection |

**Override rules:** CLI flags always take precedence over config file values.

Example config:
```toml
[output]
base_dir = "."

[crawl]
default_max_pages = 0
default_format = "markdown"

[youtube]
pause = 3.0
proxy = ""
```

---

## Commands

### `crawl`

```
doublefinger crawl <url> [options]
```

| Argument | Description |
|----------|-------------|
| `url` | Seed URL to start crawling from (required) |
| `--yt` | Treat `url` as a YouTube video or playlist and save transcripts instead of crawling — see [YouTube transcripts](#youtube-transcripts-crawl---yt) |
| `--match PATTERN` | URL glob pattern to follow links. Default: auto-derived as `<scheme>://<host>/<first-path-segment>/**` |
| `--exclude PATTERN` | URL glob pattern never to crawl. Can be given several times — see [Keeping a crawl short](#keeping-a-crawl-short) |
| `--lang CODE` | Keep one language (`en`, `pt-br`): skip URLs that name another one, such as `/fr/` or `?lang=de` |
| `--max-pages N` | Maximum pages to crawl — with `--yt` and a playlist, videos to fetch. `0` = unlimited (default: from config) |
| `-o PATH`, `--output-dir PATH` | Write the files directly into `PATH`. Default: a directory named after the site (see below), in the current directory unless `base_dir` says otherwise |
| `--browser` | Force Playwright headless browser mode (default: simple HTTP mode) |
| `--no-cache` | Disable Crawl4AI's built-in cache |
| `--wait N` | Seconds to wait after page load before extracting content. Use with `--browser` for JS-heavy SPAs (default: 0) |
| `--resume` | Skip pages already recorded in the output directory's manifest (this is the default) |
| `--force` | Re-crawl every page and rebuild the manifest from scratch. Mutually exclusive with `--resume` |
| `--pause SECONDS` | With `--yt` and a playlist: average seconds between two videos, varied at random by ±50% (default: `youtube.pause`, 3) — see [Avoiding a YouTube block](#avoiding-a-youtube-block) |
| `--proxy URL` | With `--yt`: send every request to YouTube through this proxy (default: `youtube.proxy`; `""` for none) |

**Output directory naming:**

The seed URL is converted to a directory name by reversing the hostname and prepending the first path segment:

```
https://docs.crawl4ai.com/core/
→ com.crawl4ai.docs.core
```

One `.md` file per crawled page, named from the URL path:

```
https://docs.crawl4ai.com/core/quickstart/
→ core-quickstart.md
```

**Deduplication and resuming:**

Every URL is normalized before it is fetched or written, so one page has one
identity. Normalization lowercases the scheme and host, drops the default
port, drops the `#fragment`, strips tracking parameters (`utm_*`, `fbclid`,
`gclid`, …), sorts any remaining query parameters, and removes the trailing
slash:

```
https://Example.com:443/docs/?utm_source=news#intro  →  https://example.com/docs
https://example.com/docs                             →  https://example.com/docs
```

Query parameters that are *not* tracking parameters are kept, and they are
part of the filename, so `?page=2` gets its own file instead of silently
overwriting `blog.md`.

Each output directory carries a `.doublefinger.json` manifest recording, per
page, the file written, a SHA-256 of its content, the crawl date, and the
links followed from it. A separate `unavailable` section lists URLs that
were tried and gave nothing to save (YouTube videos without a transcript,
see below); they are not pages, and `merge` carries them over. It is rewritten after every page, so an interrupted
crawl stays resumable.

Resuming is the **default**: a page already in the manifest is not fetched
again. Its recorded links are pushed back onto the queue instead, so the
crawl frontier survives across runs and only genuinely new URLs cost a
request. This is what makes repeated crawls over the same section cheap:

```bash
# First run fetches the whole /core/ subtree
doublefinger crawl https://docs.crawl4ai.com/core/

# Same subtree, different entry point: nothing is fetched twice
doublefinger crawl https://docs.crawl4ai.com/core/quickstart/
# → Crawled 0 page(s), skipped 24 already in the manifest
```

Deleting a `.md` file is enough to make the next run fetch that page again.

Because skipped pages are never re-fetched, links *added* to an already
crawled page are not discovered on a resumed run. Use `--force` to pick up
changes to a site you have already crawled:

```bash
doublefinger crawl https://docs.crawl4ai.com/core/ --force
```

### Keeping a crawl short

Some sites multiply their pages: one copy per language, archived versions,
a Markdown twin of each page, or an error page served for any address.

**`--lang`** skips URLs that name another language, in a path segment
(`/fr/`, `/pt-BR/`, `/zh_CN/`) or in the query (`lang`, `language`, `locale`,
`hl`). `--lang en` keeps `en-US` and `en-GB` too; `--lang pt-br` keeps only
that variant. A URL naming no language is always kept, because sites
usually serve their main language without a prefix. With `--lang fr`, the
unprefixed pages of an English site are therefore crawled as well.

**`--exclude`** takes the same glob patterns as `--match`, once per pattern:

```bash
doublefinger crawl https://docs.docker.com/ --exclude "*.md" --exclude "*/release-notes/*"
doublefinger crawl https://top10.owasp.org/2025/ --lang en
```

Neither applies to the seed URL. Links left out stay recorded in the
manifest, so running the same crawl again without the filter fetches them.

**Pages already seen** need no option. A page showing the same text as one
already saved is not written, and its links are not followed. This covers
redirections and copies, and ends crawls that used to run forever on sites
answering any address with the same error page. Link targets are ignored in
the comparison, images are not, and blank pages are never considered
copies. Such URLs are listed in the manifest's `duplicates` section, with
the page kept, and are not fetched again unless `--force` is given. They do
not count against `--max-pages`.

If a JavaScript site stops after one page this way, every address probably
returned the same empty shell: use `--browser --wait N`.

### YouTube transcripts (`crawl --yt`)

```
doublefinger crawl <video-or-playlist-url> --yt [--max-pages N] [--pause SECONDS] [--proxy URL] [--output-dir PATH] [--force]
```

Saves YouTube transcripts as Markdown, one file per video, without an API
key or a browser: [youtube-transcript-api](https://github.com/jdepoix/youtube-transcript-api)
reads the captions YouTube already serves to its player. Give a video URL
for one video, a playlist URL for every video of the playlist.

The file is named after the **video ID** and lands in `com.youtube` under
`base_dir`:

```
https://www.youtube.com/watch?v=dQw4w9WgXcQ
→ ./com.youtube/dQw4w9WgXcQ.md
```

The ID keeps its casing (YouTube IDs are case-sensitive, unlike other page
filenames, which are lowercased). Accepted URLs: `youtube.com/watch?v=…`,
`youtu.be/…`, `/shorts/…`, `/live/…`, `/embed/…`, `m.youtube.com`, or a bare
11-character ID. Extra parameters such as `&t=42s`, `&list=…` or `?si=…` are
ignored.

**Which transcript:** the auto-generated track reveals the language actually
spoken. A manually created track in that language is preferred (better
punctuation and names); otherwise the auto-generated one is used.
Translations into other languages are never picked.

**Document layout:** the video title as heading, then the URL, channel,
transcript language and fetch date (title and channel come from YouTube's
public oEmbed endpoint; if it fails, the title is the video ID). The text
follows in paragraphs of about a minute, each opened by a timestamp linking
to that moment of the video:

```markdown
# Rick Astley - Never Gonna Give You Up (Official Video) (4K Remaster)

- **Video:** <https://www.youtube.com/watch?v=dQw4w9WgXcQ>
- **Channel:** [Rick Astley](https://www.youtube.com/@RickAstleyYT)
- **Transcript:** English
- **Fetched:** 2026-12-29

---

[0:01](https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=1s) ♪ We're no strangers to love ♪ …
```

**Playlists:** a playlist URL saves one note per video, each in its own
`<video-id>.md` in the same `com.youtube` directory:

```bash
doublefinger crawl "https://www.youtube.com/playlist?list=PLxxxxxxxx" --yt
# Playlist "My list": 24 video(s) → ./com.youtube
# [1/24] https://www.youtube.com/watch?v=…
# Saved "…" (English) → ./com.youtube/….md
# …
# Playlist "My list": 21 saved, 2 already in ./com.youtube, 1 without transcript.
```

The video list is read with [yt-dlp](https://github.com/yt-dlp/yt-dlp) in
"flat" mode: nothing is downloaded, and playlists of any length come back
whole. Only the playlist page counts as a playlist: a video opened from a
playlist (`watch?v=…&list=…`) saves that one video, and doublefinger prints
the playlist URL to use for the rest. Personal lists such as Watch Later
need a signed-in account and cannot be read.

`--max-pages N` caps the videos fetched in one run (videos already saved do
not count), handy to try a long playlist or to spread it over several runs.
A pause separates two fetches (3 seconds on average, see below), so a long
playlist does not hit YouTube with a burst of requests.

**Quote the URL.** A URL with `&` (such as `watch?v=…&list=…`) must be in
quotes: unquoted, the shell cuts the command at `&` and runs the first half
in the background.

#### Avoiding a YouTube block

YouTube refuses requests from an IP that sends too many of them
(`IpBlocked`, `RequestBlocked`). The run then stops; the videos saved so
far are kept, and the same command later picks up where it ended.

**Which connection to use:**

- **Your home connection**, gently, is the best start: batches of 15 videos
  (`--max-pages 15`), a pause of 20 seconds, a few hours between batches.
  Blocks can come after some 30 videos in a row, and last hours to days.
- **A rotating residential proxy** (`--proxy`, below) suits large volumes:
  it changes IP by itself, and a block does not hit your own.
- **A VPN** keeps a block away from your own IP, but its shared IPs are
  often refused from the start ("Sign in to confirm you're not a bot",
  reported as `RequestBlocked`). In January 2027, three Proton VPN servers
  in three countries were refused while a home connection worked.

A single video is not a reliable test: YouTube may serve a very popular one
to an IP it refuses for the others.

**Check the outgoing IP**: every `--yt` run starts with a line such as
`Outgoing IP: 192.0.2.7`, and a block message repeats it. If it has not
changed after switching VPN server, the VPN is not carrying the traffic. It
is the IP Google sees, or Cloudflare if Google does not answer. Nothing else
can carry a block over: each run uses a new connection and no cookies.

Either way, keep a pause between videos. To get through long playlists:

- **`--pause SECONDS`** spaces the videos further apart. Each pause is drawn
  at random between half and one and a half times the value, since evenly
  spaced requests look like a robot. `--pause 10` averages 10 s (5 to 15 s).
  Set `youtube.pause` in the config to change the default.
- **`--max-pages N`** spreads a playlist over several runs.
- **`--proxy URL`** sends every request — transcripts, titles, the playlist
  listing — through a proxy: `http://[user:password@]host:port` (or
  `https://`). Cloud server IPs are blocked much sooner than home ones;
  a rotating residential proxy, which changes IP on each request, is the
  most reliable fix. With [Webshare](https://www.webshare.io/) "Residential"
  proxies, for example:

  ```bash
  doublefinger crawl "https://www.youtube.com/playlist?list=PL…" --yt \
      --proxy "http://USERNAME-rotate:PASSWORD@p.webshare.io:80"
  ```

  To always use it, set `youtube.proxy` in the config (`--proxy ""` turns
  it off for one run). Messages show only `host:port`, never the password.
  Each request opens a new connection, so a rotating proxy gives it another
  IP. A video that is refused, or fails on a network error, is tried up to
  5 times through the proxy before giving up; after 5 blocks, or if the
  proxy stays unreachable, the run stops with an error.

**Recommended settings after a block**, in
`~/.config/doublefinger/config.toml`:

```toml
[youtube]
pause = 20.0
proxy = ""    # or "http://USERNAME-rotate:PASSWORD@p.webshare.io:80"
```

A block usually lifts by itself after some hours to a day or more. Wait,
try a single video, then go on in small batches (`--max-pages 15`).

**Keeping the proxy password safe:**

- Write it only in `~/.config/doublefinger/config.toml`, never in
  `config.example.toml`, which is committed to Git. A password given to
  `--proxy` stays in the shell history.
- Make the file readable by you alone:
  `chmod 600 ~/.config/doublefinger/config.toml`
- Percent-encode special characters in the password: `@` is `%40`, `:` is
  `%3A`, `/` is `%2F`.

**No duplicates:** a note is named after its video ID, so a video whose
`<video-id>.md` is already in the directory is skipped — whether it came
from a single `--yt` run, from another playlist, or was put there by hand.
A video present in several playlists is fetched once; a video listed twice
in one playlist is handled once. `--force` fetches the notes again.

Transcripts are recorded in the directory's `.doublefinger.json` like
crawled pages, so `list` counts them and `merge` handles them.
`--output-dir` replaces `com.youtube`. Crawl-only flags (`--match`,
`--exclude`, `--lang`, `--browser`, `--no-cache`, `--wait`) are ignored with a notice.

**Errors:** a video without captions, private, or age-restricted is
reported with the reason YouTube gave, and no file is written. In a
playlist the run goes on with the next video, and the command exits with
status 1 at the end so a script can tell the playlist is incomplete. If
YouTube starts refusing requests from your IP, the run stops: run the same
command later, the videos already saved are skipped.

**Videos without a transcript are remembered.** When the failure belongs
to the video — captions disabled, no transcript, video deleted, private or
age-restricted — it is recorded in the manifest's `unavailable` section,
with the reason and the date:

```json
"unavailable": {
  "https://www.youtube.com/watch?v=685V77JiHCg": {
    "checked_at": "2026-12-29T11:21:38",
    "reason": "Subtitles are disabled for this video"
  }
}
```

Later playlist runs skip those videos without asking YouTube again (they
do not count against `--max-pages`, and do not make the run exit 1):

```
Playlist "My list": 1 saved, 20 already in ./com.youtube, 0 without transcript.
3 video(s) skipped: recorded earlier as having no transcript (use --force to try them again).
```

`--force` tries them again — captions are sometimes added later. A
single-video `--yt` run always tries, and updates the record either way. A
block or a network error is passing, and never recorded.

### `list`

```
doublefinger list
```

Lists all crawl output directories under `base_dir` (by default, the current directory). Displays directory name, file count, total size, and last modified date.

### `merge`

```
doublefinger merge <dir> [<dir> ...] --into <dest> [--dry-run]
```

| Argument | Description |
|----------|-------------|
| `dir ...` | Crawl directories to merge, as names shown by `list` or as paths. Processed in order: the first one listed wins ties |
| `--into DEST` | Destination directory, as a name or a path. Created if missing (required) |
| `--dry-run` | Report what would be merged without writing anything |

Crawling a site from several entry points leaves the same pages spread over
several directories — a root crawl and a section crawl both hold
`docs-intro.md`. `merge` folds them into one directory without ever
overwriting a page silently.

Identity is decided in two steps:

1. **By URL.** The source manifests say which URL produced which file, so the
   same page collected twice is recognised even if its content has changed
   since. When two copies disagree, the more recently crawled one wins.
2. **By content hash.** Files with no manifest entry — a directory from an
   older version, or one you assembled by hand — are still de-duplicated when
   their bytes are identical.

A filename that two *genuinely different* pages would claim is never
overwritten: the second copy gets a short digest suffix and the rename is
reported.

```bash
doublefinger merge com.site com.site.docs --into com.site.all
```

```
  copy      com.site/about.md → about.md
  copy      com.site/docs-intro.md → docs-intro.md
  copy      com.site.docs/docs-api.md → docs-api.md
  replace   com.site.docs/docs-intro.md (newer than the copy already merged)

Merged 2 directories into ./com.site.all: 3 page(s), 3 copied, 0 duplicate(s) skipped.
```

The merge is **non-destructive**: sources are copied, never moved or removed,
and anything already in the destination is preserved and never replaced by an
older source. Re-running the same merge is a no-op. The destination receives
its own manifest, so it stays resumable by a later `crawl`.

Use `--dry-run` first when merging directories you care about:

```bash
doublefinger merge com.site com.site.docs --into com.site.all --dry-run
```

---

## How to Run

**1. Clone and install:**

```bash
git clone https://github.com/oliviercardoen/doublefinger
cd doublefinger
./install.sh                  # or ./install.sh --no-system-deps: no apt, no sudo
```

`install.sh` is the only installer, and it is idempotent:

1. installs `python3-venv` with apt (skipped by `--no-system-deps`);
2. creates `.venv`, or **rebuilds** it when it was built by another Python
   than the current `python3` (after a 3.13 → 3.14 upgrade, the old venv's
   packages are no longer importable);
3. installs the project into it as a package — `pip install .`, so the whole
   dependency graph from `pyproject.toml` is resolved in one pass;
4. installs Playwright's Chromium (in `~/.cache/ms-playwright`) and, unless
   `--no-system-deps`, its system libraries;
5. links `~/.local/bin/doublefinger` to the venv's console script, and warns
   if `~/.local/bin` is not on `PATH`.

No venv activation is ever needed. Your settings
(`~/.config/doublefinger/config.toml`) and crawl outputs are never touched.

**Updating:** `git pull && ./install.sh`. The command runs the installed copy
of the package, not the checkout: re-run `install.sh` after changing the code.

**Upgrading from 0.3.0 or older:** those versions wrote a launcher to
`/usr/local/bin/doublefinger` that runs `doublefinger.py`, which no longer
exists. `install.sh` removes it (with sudo), or tells you to under
`--no-system-deps`: `sudo rm /usr/local/bin/doublefinger`.

**2. Crawl a site:**

```bash
# Crawl the core section of docs.crawl4ai.com
doublefinger crawl https://docs.crawl4ai.com/core/

# Limit to 10 pages
doublefinger crawl https://docs.crawl4ai.com/core/ --max-pages 10

# Use headless browser mode
doublefinger crawl https://docs.crawl4ai.com/core/ --browser

# Custom output directory
doublefinger crawl https://docs.crawl4ai.com/core/ -o /tmp/my-crawl

# Explicit match pattern
doublefinger crawl https://docs.crawl4ai.com/ --match "https://docs.crawl4ai.com/**"

# Crawl a JavaScript-heavy jobs page with browser + wait
doublefinger crawl https://jobs.proximus.com/be/en/proximus \
  --browser --wait 3
```

**3. Save a YouTube transcript:**

```bash
doublefinger crawl "https://www.youtube.com/watch?v=dQw4w9WgXcQ" --yt
# → ./com.youtube/dQw4w9WgXcQ.md

# Every video of a playlist, one note each, already saved ones skipped
doublefinger crawl "https://www.youtube.com/playlist?list=PLxxxxxxxx" --yt
```

**4. List outputs:**

```bash
doublefinger list
```

**5. Merge directories collected from different entry points:**

```bash
doublefinger merge com.crawl4ai.docs com.crawl4ai.docs.core --into com.crawl4ai.all
```

---

## Development

Work in the checkout, then:

```bash
./run_tests.sh                # tests run against the sources being edited
./install.sh --no-system-deps # refresh the installed command with your changes
```

`run_tests.sh` uses `.venv/bin/python` explicitly and runs from the checkout,
so the tests exercise the code you edit, not the installed copy. It stops with
a clear message when `.venv` is missing.

To run the command from the checkout without reinstalling:
`.venv/bin/python -m doublefinger --help` from the repository root.

---

## Testing

**Run tests:**

```bash
./run_tests.sh        # or ./run_tests.sh -v
```

**Test files:**

| File | Covers |
|------|--------|
| `tests/test_config.py` | Config creation with defaults, reading existing config, tilde expansion in `base_dir`, `config.example.toml` in step with the defaults, default `base_dir` following the current directory, `crawl` output directory with and without `-o`/`--output-dir`, malformed TOML error handling, CLI flag overrides, console script declared in `pyproject.toml` points at a callable, `python -m doublefinger` runs the same `main`, `--version` |
| `tests/test_outputs.py` | URL normalization (slash, case, port, fragment, tracking params, query sorting), output directory name derivation (5 URL cases), per-page filename derivation including query and long-name truncation, directory creation, `list` metadata |
| `tests/test_manifest.py` | Manifest save/load round-trip, content hashing, corrupt and malformed manifest handling, recorded-page checks against files on disk, exclusion from `list` counts, `unavailable` records (round-trip, old manifests without the section, malformed section, cleared when the page is saved) |
| `tests/test_merge.py` | `unavailable` records kept from sources and destination, dropped when a merged page covers them; directory resolution by name or path, de-duplication by URL and by content hash, recency arbitration, filename conflict renaming, manifest-less directories, destination preservation, dry run, source immutability, error cases, CLI parsing |
| `tests/test_youtube.py` | Video ID extraction from every URL form (case kept, non-video URLs rejected), playlist URL detection (a video opened from a playlist stays a video), transcript choice by spoken language, Markdown header and timestamped paragraphs, oEmbed failure fallback, manifest recording, skip on second run, `--force`, missing-transcript error; playlists: one note per video, videos already saved by another playlist or by hand not fetched, in-playlist duplicates, failures that continue vs. blocking that stops, videos without transcript recorded and not asked again (`--force` retries, success clears the record, passing failures not recorded, single runs always try), `--max-pages`, pause between fetches, yt-dlp listing and errors; `--yt` CLI wiring (`com.youtube`, `--output-dir`, `--max-pages`, exit status, ignored flags) |
| `tests/test_crawler.py` | URL match pattern auto-derivation (3 cases), failed page warning without crash, `max_pages` stops after N pages, `--wait` default/value/negative validation, `delay_before_return_html` passed to Crawl4AI, URL-variant deduplication, relative link resolution, resume/`--force` behaviour, frontier restoration, `--exclude` and `--lang` (seed kept, filter lifted on a later run), pages with already saved text (error page served everywhere, resume, older manifests, blank pages) |

All tests use `tempfile` for filesystem operations and `unittest.mock` only for Crawl4AI HTTP calls and YouTube requests: none touches the network.

---

## TODO

Known gaps with the application contract (`apps/SPECS.md`), on purpose for now:

- **No lockfile (5.2).** Dependencies are unpinned (`crawl4ai`,
  `youtube-transcript-api`, `yt-dlp`), so two installs months apart resolve
  different versions. yt-dlp and youtube-transcript-api follow YouTube's
  changes closely; pinning them would break YouTube support sooner than an
  upgrade would.
- **Not installed with pipx yet (5.3).** Still in active development: a venv
  in the checkout keeps `run_tests.sh` and `install.sh` simple. Nothing
  blocks the move: the package ships no resource read from the checkout.
- **Config location not overridable (4.3).** `~/.config/doublefinger/config.toml`
  is fixed: there is no `--config` flag nor environment variable yet.
  `--output-dir` covers the common need.
- **`playwright install-deps` is Ubuntu/Debian only.** On Kali it may fail;
  `install.sh` then warns and goes on, since the libraries are usually
  already present on a desktop.

---

## Changelog

### v0.7.0 — 2027-01-02 — Outgoing IP
- `--yt` prints the outgoing IP when a run starts, and again when YouTube
  blocks it, to check that a VPN or a proxy is really used
- The block message suggests another VPN server
- TDD: 5 new tests written and passing (208 total)

### v0.6.1 — 2027-01-01 — Proxy rotation
- Fixed `--proxy` with a rotating proxy: the connection was kept open from
  one video to the next, and so was the IP. Each request now opens its own
- Through a proxy, a video that is blocked or fails on a network error is
  tried up to 5 times instead of stopping the run at the first refusal
- When the proxy itself is blocked, the message says so and suggests a
  rotating residential one
- TDD: 5 new tests written and passing (202 total)

### v0.6.0 — 2026-12-31 — Avoiding YouTube blocks
- Added `--pause SECONDS` (`--yt` with a playlist): average pause between two
  videos, drawn at random within ±50%. The default goes from a fixed 1 s to
  3 s on average, and is set by `youtube.pause` in the config
- Added `--proxy URL` (`--yt`): transcripts, titles and playlist listings go
  through an HTTP(S) proxy, e.g. a rotating residential one. Default from
  `youtube.proxy`; `--proxy ""` disables it for one run. Messages never show
  the proxy's credentials; an unreachable proxy stops the run with a clear
  error instead of a traceback
- When YouTube blocks the IP, the message now suggests `--pause`,
  `--max-pages` and `--proxy`
- A network error on one video is reported and the playlist goes on,
  instead of a traceback
- New `[youtube]` config section. Upgrading: an existing config file needs
  no change, the defaults apply
- TDD: 20 new tests written and passing (197 total)

### v0.5.0 — 2026-12-31 — Save in the current directory
- `base_dir` defaults to `"."`: without `-o`, `crawl` (and `--yt`) saves in
  the directory the command is run from instead of `~/Downloads`; `list` and
  `merge` look there too
- Added `-o` as a short form of `--output-dir`
- Upgrading: an existing `~/.config/doublefinger/config.toml` keeps its
  `base_dir`. Set it to `"."` to get the new behaviour
- TDD: 3 new tests written and passing

### v0.4.0 — 2026-12-29 — Packaging
- doublefinger is now a Python package with a `pyproject.toml`, following
  the contract for our command-line applications (`apps/SPECS.md`): the
  modules moved into `doublefinger/`, `doublefinger.py` became
  `doublefinger/cli.py`, and `doublefinger` is a console script
  (`python -m doublefinger` works too)
- `pyproject.toml` is the only list of dependencies: `requirements.txt` is
  gone, and `install.sh` runs `pip install .`, one resolution for the whole
  graph
- `install.sh` rewritten: idempotent, `--no-system-deps`, rebuilds a venv
  made by another Python, links `~/.local/bin/doublefinger` instead of
  writing `/usr/local/bin/doublefinger` (the old launcher is removed),
  warns when `~/.local/bin` is not on `PATH`
- `setup.sh` removed: `install.sh` is the single entry point; tests run with
  `run_tests.sh`, on the venv's interpreter
- Version read from `doublefinger/__init__.py` by `pyproject.toml`
- Known gaps listed in a TODO section
- Breaking: `python doublefinger.py …` no longer exists; use `doublefinger …`
  or `python -m doublefinger …`

### v0.3.0 — 2026-12-29 — Shorter crawls
- Added `--lang CODE`: skips URLs that name another language, in the path
  or in the query
- Added `--exclude PATTERN`, repeatable: URL patterns never to crawl
- A page showing the same text as a saved page is no longer written, and its
  links are not followed. This ends endless crawls on sites that answer any
  address with the same error page
- The manifest gains a `duplicates` section and a `text_sha256` per page;
  manifests from older versions still work, and `merge` carries the
  duplicates over
- TDD: 20 new tests written and passing (173 total)

### v0.2.0 — 2026-12-29 — YouTube transcripts
- Added `crawl <url> --yt`: saves YouTube transcripts as Markdown, one
  `com.youtube/<video-id>.md` per video, through youtube-transcript-api
  (no API key, no browser). The video ID keeps its casing
- Playlists: a playlist URL (`…/playlist?list=…`) saves every video, the
  list read with yt-dlp without downloading anything. A video opened from
  a playlist (`watch?v=…&list=…`) saves that video only and prints the
  playlist URL
- The transcript in the spoken language is chosen, manual over
  auto-generated, never a translation. The note carries title, channel,
  language and fetch date, then paragraphs of about a minute opened by
  timestamps linking back to the video
- No duplicates: a video whose note is already in the directory is
  skipped, whether it came from another playlist, a single run, or by
  hand; `--force` fetches again. Transcripts are recorded in the manifest,
  so `list` and `merge` handle them
- Videos without a transcript are remembered in the manifest's new
  `unavailable` section (reason and date) when the failure belongs to the
  video; playlist runs skip them, `--force` retries them, a single-video
  run always tries. Blocks and network errors are never recorded, and a
  block stops a playlist run, which a later run resumes
- `--max-pages` caps the videos fetched from a playlist; one-second pause
  between fetches. A playlist with a video that could not be saved exits 1
- `merge` carries `unavailable` records over
- Added `--version`
- New dependencies: `youtube-transcript-api`, `yt-dlp`
- TDD: 74 new tests written and passing (153 total)

### v0.1.5 — 2026-08-30
- Added the `merge` command: folds several crawl directories into one,
  de-duplicating by URL first and by content hash second
- Conflicting copies of the same page are resolved by crawl date; two
  different pages claiming one filename are both kept, with a digest suffix
- Non-destructive: sources are copied, existing destination content is
  preserved, and re-running a merge is a no-op
- The merged directory receives its own manifest and stays resumable
- Added `--dry-run` to report a merge without writing anything
- Pages are now written as explicit UTF-8, so content hashes match the bytes
  on disk regardless of locale
- TDD: 18 new tests written and passing (79 total)

### v0.1.4 — 2026-08-30
- Added URL normalization: one page now has one identity, so variants
  differing only by trailing slash, case, default port, fragment or tracking
  parameters are crawled and written once
- Query strings are kept in page filenames, so paginated URLs no longer
  overwrite each other
- Added a per-directory `.doublefinger.json` manifest (`manifest.py`)
  recording file, content hash, crawl date and followed links
- Added `--resume` (default) and `--force` flags to `crawl`
- Relative link hrefs are now resolved against the page instead of dropped
- A section index (`/docs`) is no longer excluded from its own `/docs/**` subtree
- Long page paths are truncated with a digest suffix instead of failing to write
- TDD: 35 new tests written and passing (61 total)

### v0.1.3 — 2026-04-17
- Added `--wait N` flag to `crawl` command
- Passes `delay_before_return_html` to Crawl4AI for SPA support
- TDD: 5 new tests written and passing (26 total)
- README: updated Commands and How to Run sections

### v0.1.2 — 2026-04-17
- Renamed `build.sh` to `setup.sh` (development environment setup)
- Added `install.sh` (system-wide installation of the `doublefinger` command)
- README: updated How to Run section, added Development section
- TDD: added `test_entry_point_importable` (21 tests, 21 passing)

### v0.1.1 — 2026-04-17
- README: replaced example URLs with Crawl4AI documentation site
- No code changes

### v0.1.0 — 2026-04-17
- Initial implementation: `crawl` and `list` commands
- TDD: 20 tests written, 20 passing
- Modules: `config`, `outputs`, `crawler`, CLI wiring (`doublefinger.py`)
