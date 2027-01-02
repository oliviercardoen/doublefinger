"""YouTube transcript download for doublefinger (``crawl <url> --yt``).

A video URL saves that video's transcript; a playlist URL
(``…/playlist?list=…``) saves one note per video of the playlist, listed
with yt-dlp without downloading anything.

Fetches a video's transcript with youtube-transcript-api — which reads the
captions YouTube already serves to its player, so no API key and no
headless browser are needed — and writes it as one Markdown file named
after the video ID, e.g. ``dQw4w9WgXcQ.md``, in a ``com.youtube`` directory.

The video ID is kept exactly as YouTube spells it: IDs are case-sensitive,
so lowercasing them like other page filenames could make two videos
collide.

Transcript choice: YouTube's auto-generated track is in the language that
is actually spoken, so its language is taken as the video's own. A
manually created track in that language is preferred (better punctuation
and names); otherwise the auto-generated one is used. Translations into
other languages are never picked by default.

The title and channel come from YouTube's public oEmbed endpoint. If that
request fails, the transcript is still saved, titled with the video ID.

Transcripts are recorded in the directory's ``.doublefinger.json``
manifest like crawled pages, so ``list`` and ``merge`` treat them alike.

No duplicates: a video is known by its ID and its note by that ID, so a
video whose ``<id>.md`` is already in the directory is skipped — whether it
came from a single run, another playlist, or was put there by hand — unless
``--force`` is given.

Videos without a transcript are remembered too: a failure that will not
fix itself (captions disabled, no transcript, video deleted, private or
age-restricted) is recorded in the manifest's ``unavailable`` section, and
playlist runs skip those videos instead of asking YouTube again. ``--force``
retries them; a single-video run always tries, and updates the record.
Passing failures (a block, a network error) are never recorded.

Staying under YouTube's rate limit: playlist fetches are spaced by a pause
that varies at random around its average (``--pause``), and every request
— transcript, title, playlist listing — can go through a proxy
(``--proxy``), such as a rotating residential one. Through a proxy, every
request opens its own connection, which is what makes a rotating proxy
change IP, and a refused or failed video is tried again a few times.

The outgoing IP is printed when a run starts and when YouTube blocks it, so
that a change of VPN server can be checked. Nothing is kept between two
runs: each one starts with a new connection and no cookies.
"""

import ipaddress
import json
import random
import re
import time
from datetime import date
from http.client import HTTPException
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import ProxyHandler, build_opener, urlopen

try:
    from youtube_transcript_api import (
        CouldNotRetrieveTranscript,
        YouTubeTranscriptApi,
    )
except ImportError:
    # Same deferral as crawler.py: importable and testable without the
    # dependency, with a clear error only when --yt is actually used.
    YouTubeTranscriptApi = None

    class CouldNotRetrieveTranscript(Exception):
        """Placeholder so ``except`` clauses work without the library."""

try:
    # Rate limit and IP ban: YouTube refusing the client, not one video
    # lacking captions.
    from youtube_transcript_api import IpBlocked, RequestBlocked

    _BLOCKING_ERRORS = (RequestBlocked, IpBlocked)
except ImportError:
    _BLOCKING_ERRORS = ()

try:
    from youtube_transcript_api.proxies import GenericProxyConfig

    class RotatingProxyConfig(GenericProxyConfig):
        """A proxy whose connections are closed after each request.

        A rotating proxy picks an IP per connection: kept alive, as
        ``GenericProxyConfig`` does, one connection means one IP for a whole
        playlist. Retries are left to :func:`_fetch_transcript`: the
        library's own turn a repeated 429 into a plain network error.
        """

        @property
        def prevent_keeping_connections_alive(self) -> bool:
            return True
except ImportError:
    RotatingProxyConfig = None

try:
    # youtube-transcript-api talks to YouTube through requests.
    from requests.exceptions import ProxyError, RequestException
except ImportError:
    class ProxyError(Exception):
        """Placeholder so ``except`` clauses work without requests."""

    class RequestException(Exception):
        """Placeholder so ``except`` clauses work without requests."""

try:
    # Failures that belong to the video and will not change by asking
    # again: worth remembering so a playlist run does not repeat them.
    from youtube_transcript_api import (
        AgeRestricted,
        InvalidVideoId,
        NoTranscriptFound,
        TranscriptsDisabled,
        VideoUnavailable,
        VideoUnplayable,
    )

    _PERMANENT_ERRORS = (
        AgeRestricted,
        InvalidVideoId,
        NoTranscriptFound,
        TranscriptsDisabled,
        VideoUnavailable,
        VideoUnplayable,
    )
except ImportError:
    _PERMANENT_ERRORS = ()

try:
    import yt_dlp
except ImportError:
    # Only playlists need it, to list their videos.
    yt_dlp = None

from .manifest import (
    load_manifest,
    record_page,
    record_unavailable,
    save_manifest,
    unavailable_entry,
)
from .outputs import normalize_url

# Directory, under the configured base_dir, that receives every transcript.
OUTPUT_DIR_NAME = "com.youtube"

# Transcript lines are grouped into paragraphs of about this many seconds,
# each opened by a timestamp linking back to that moment of the video.
PARAGRAPH_SECONDS = 60

# Average pause between two videos of a playlist, so a long playlist does
# not hit YouTube with a burst of requests (which is what gets an IP
# blocked). Each pause is drawn at random within +/- PAUSE_JITTER of it:
# evenly spaced requests look like a robot.
PAUSE_SECONDS = 3.0
PAUSE_JITTER = 0.5

# Proxy URL schemes accepted by --proxy. SOCKS would need PySocks.
PROXY_SCHEMES = ("http", "https")

# How many times a video is tried through a proxy before giving up: with a
# rotating one, each attempt comes from another IP. Without a proxy the IP
# would be the same, so there is a single attempt.
PROXY_ATTEMPTS = 5

# Printed when YouTube blocks the IP, without and with a proxy.
_BLOCKED_HINT = ("To avoid it: a longer --pause between videos, --max-pages to "
                 "spread a playlist over several runs, or --proxy. With a VPN, try "
                 "another server and check that the IP changed.")
_BLOCKED_PROXY_HINT = ("Check that the proxy is a rotating residential one: fixed and "
                       "datacenter IPs are often blocked already.")

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
_SHORT_HOSTS = {"youtu.be", "www.youtu.be"}
_PLAYLIST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,}$")
# Path prefixes followed by the video ID: /shorts/<id>, /live/<id>, …
_ID_PATH_PREFIXES = {"shorts", "live", "embed", "v"}

_OEMBED_URL = "https://www.youtube.com/oembed"


def extract_video_id(url: str):
    """Return the 11-character video ID of a YouTube URL, or ``None``.

    Accepted forms::

        https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s  →  dQw4w9WgXcQ
        https://youtu.be/dQw4w9WgXcQ?si=abc                →  dQw4w9WgXcQ
        https://www.youtube.com/shorts/dQw4w9WgXcQ         →  dQw4w9WgXcQ
        https://m.youtube.com/watch?v=dQw4w9WgXcQ          →  dQw4w9WgXcQ
        https://www.youtube.com/live/dQw4w9WgXcQ           →  dQw4w9WgXcQ
        https://www.youtube.com/embed/dQw4w9WgXcQ          →  dQw4w9WgXcQ
        dQw4w9WgXcQ                                        →  dQw4w9WgXcQ

    Args:
        url: A YouTube video URL, or a bare video ID.

    Returns:
        The video ID with its original casing, or ``None`` when ``url`` is
        not a recognised YouTube video address.
    """
    url = url.strip()
    if _VIDEO_ID_RE.match(url):
        return url

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    segments = [s for s in parsed.path.split("/") if s]

    candidate = None
    if host in _SHORT_HOSTS and segments:
        candidate = segments[0]
    elif host in _YOUTUBE_HOSTS:
        if segments == ["watch"]:
            candidate = (parse_qs(parsed.query).get("v") or [None])[0]
        elif len(segments) >= 2 and segments[0] in _ID_PATH_PREFIXES:
            candidate = segments[1]

    if candidate and _VIDEO_ID_RE.match(candidate):
        return candidate
    return None


def _playlist_param(url: str):
    """Return the ``list=`` value of a YouTube URL, or ``None``."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host not in _YOUTUBE_HOSTS and host not in _SHORT_HOSTS:
        return None
    value = (parse_qs(parsed.query).get("list") or [None])[0]
    return value if value and _PLAYLIST_ID_RE.match(value) else None


def extract_playlist_id(url: str):
    """Return the playlist ID of a YouTube *playlist* URL, or ``None``.

    Only the playlist page itself counts::

        https://www.youtube.com/playlist?list=PLxyz  →  PLxyz

    A video opened from a playlist (``watch?v=…&list=…``) is a video URL:
    it saves that one video, as before. :func:`save_transcript` then points
    at the playlist URL to use for the whole playlist.
    """
    parsed = urlparse(url.strip())
    if parsed.path.rstrip("/") != "/playlist":
        return None
    return _playlist_param(url)


def watch_url(video_id: str) -> str:
    """Return the canonical watch URL of a video, used as its manifest key."""
    return normalize_url(f"https://www.youtube.com/watch?v={video_id}")


# Pages that answer with the caller's IP. Google's comes first: it is the IP
# YouTube sees, even when a VPN only carries part of the traffic.
_IP_SOURCES = (
    ("https://redirector.googlevideo.com/report_mapping?di=no", re.compile(r"^(\S+) =>")),
    ("https://www.cloudflare.com/cdn-cgi/trace", re.compile(r"^ip=(\S+)", re.MULTILINE)),
)


def _opener(proxy: str = None):
    """Return the function that opens URLs, through ``proxy`` when given."""
    if proxy:
        return build_opener(ProxyHandler({"http": proxy, "https": proxy})).open
    return urlopen


def outgoing_ip(proxy: str = None, timeout: float = 5) -> str:
    """Return the public IP requests come from, or "unknown".

    Args:
        proxy: Proxy URL to ask through; ``None`` connects directly. A
            rotating proxy may use another IP for the next request.
        timeout: Seconds before each source is abandoned.
    """
    open_url = _opener(proxy)
    for url, pattern in _IP_SOURCES:
        try:
            with open_url(url, timeout=timeout) as response:
                match = pattern.search(response.read(4096).decode("utf-8", "replace"))
            if match:
                return str(ipaddress.ip_address(match.group(1)))
        except (OSError, HTTPException, ValueError):
            continue
    return "unknown"


def fetch_video_info(video_id: str, timeout: float = 10, proxy: str = None) -> dict:
    """Return the video's title and channel from YouTube's oEmbed endpoint.

    Args:
        video_id: The video ID.
        timeout: Seconds before the request is abandoned.
        proxy: Proxy URL to send the request through; ``None`` connects
            directly.

    Returns:
        A dict with ``title``, ``author_name`` and ``author_url`` when
        available. Any failure (network, private video, unexpected answer)
        yields an empty dict: the title is a nicety, not a requirement.
    """
    query = urlencode({"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"})
    url = f"{_OEMBED_URL}?{query}"
    try:
        with _opener(proxy)(url, timeout=timeout) as response:
            data = json.load(response)
    except (URLError, OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: data[k] for k in ("title", "author_name", "author_url") if data.get(k)}


def _base_language(code: str) -> str:
    """Return the base of a language code: ``en-US`` → ``en``."""
    return code.split("-")[0].lower()


def pick_transcript(transcripts):
    """Choose the transcript in the language the video is spoken in.

    The auto-generated track, when present, gives the spoken language; a
    manually created track in that language wins over it. Without any
    auto-generated track, the first manually created one is used.

    Args:
        transcripts: An iterable of transcript objects exposing
            ``language_code`` and ``is_generated`` (a ``TranscriptList``).

    Returns:
        The chosen transcript object.

    Raises:
        LookupError: If ``transcripts`` is empty.
    """
    transcripts = list(transcripts)
    generated = [t for t in transcripts if t.is_generated]
    manual = [t for t in transcripts if not t.is_generated]

    if generated:
        spoken = _base_language(generated[0].language_code)
        for transcript in manual:
            if _base_language(transcript.language_code) == spoken:
                return transcript
        return generated[0]
    if manual:
        return manual[0]
    raise LookupError("this video lists no transcript")


def format_timestamp(seconds: float) -> str:
    """Format a position in seconds as ``m:ss``, or ``h:mm:ss`` past an hour."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def build_markdown(
    video_id: str,
    snippets,
    info: dict,
    language: str,
    fetched_on: date,
    paragraph_seconds: int = PARAGRAPH_SECONDS,
) -> str:
    """Render a transcript as a Markdown document.

    The document opens with the title and a short metadata list (video
    URL, channel, transcript language, fetch date), then the text in
    paragraphs of about ``paragraph_seconds``. Each paragraph starts with a
    timestamp that links to that moment of the video.

    Args:
        video_id: The video ID.
        snippets: Iterable of objects exposing ``text`` and ``start``
            (seconds), in playback order.
        info: Output of :func:`fetch_video_info`; may be empty.
        language: Human-readable transcript language, e.g.
            ``"English (auto-generated)"``.
        fetched_on: Date the transcript was fetched.
        paragraph_seconds: Approximate length of each paragraph.

    Returns:
        The Markdown text, ending with a newline.
    """
    url = f"https://www.youtube.com/watch?v={video_id}"
    title = info.get("title") or video_id

    lines = [f"# {title}", "", f"- **Video:** <{url}>"]
    if info.get("author_name"):
        author = info["author_name"]
        if info.get("author_url"):
            author = f"[{author}]({info['author_url']})"
        lines.append(f"- **Channel:** {author}")
    lines.append(f"- **Transcript:** {language}")
    lines.append(f"- **Fetched:** {fetched_on.isoformat()}")
    lines += ["", "---", ""]

    paragraphs = []
    current, start = [], None
    for snippet in snippets:
        # Captions carry hard line breaks sized for the player; they mean
        # nothing in prose.
        text = " ".join(snippet.text.split())
        if not text:
            continue
        if start is None:
            start = snippet.start
        elif snippet.start - start >= paragraph_seconds:
            paragraphs.append((start, current))
            current, start = [], snippet.start
        current.append(text)
    if current:
        paragraphs.append((start, current))

    for para_start, texts in paragraphs:
        link = f"{url}&t={int(para_start)}s"
        lines.append(f"[{format_timestamp(para_start)}]({link}) {' '.join(texts)}")
        lines.append("")

    return "\n".join(lines).rstrip("\n") + "\n"


class TranscriptError(Exception):
    """A video's transcript could not be saved.

    Attributes:
        blocked: True when YouTube refused the request itself (rate limit or
            IP ban) rather than lacking a transcript for this video. Every
            following request would fail the same way, so a playlist run
            stops there.
        permanent: True when the failure belongs to the video (captions
            disabled, video deleted…) and asking again would not help. Only
            those are recorded in the manifest.
    """

    def __init__(self, message: str, blocked: bool = False, permanent: bool = False):
        super().__init__(message)
        self.blocked = blocked
        self.permanent = permanent


def validate_proxy(proxy: str) -> str:
    """Return ``proxy`` if it is a usable proxy URL, else raise ValueError.

    Accepted: ``http://[user:password@]host:port`` or the ``https://``
    form. The port is required: proxies rarely listen on 80 or 443.
    """
    parsed = urlparse(proxy)
    try:
        port = parsed.port
    except ValueError:
        port = None
    if parsed.scheme not in PROXY_SCHEMES or not parsed.hostname or port is None:
        raise ValueError(
            f"{proxy!r} is not a proxy URL (expected http://[user:password@]host:port)"
        )
    return proxy


def describe_proxy(proxy: str) -> str:
    """Return ``host:port`` of a proxy URL, without its credentials, for messages."""
    parsed = urlparse(proxy)
    return f"{parsed.hostname}:{parsed.port}"


def pause_duration(pause: float) -> float:
    """Return a pause drawn at random around ``pause`` (+/- PAUSE_JITTER)."""
    if pause <= 0:
        return 0.0
    return random.uniform(pause * (1 - PAUSE_JITTER), pause * (1 + PAUSE_JITTER))


def _new_api(proxy: str = None):
    """Return a ``YouTubeTranscriptApi``, or exit if the library is missing.

    Args:
        proxy: Proxy URL every transcript request goes through; ``None``
            connects directly.
    """
    if YouTubeTranscriptApi is None:
        raise SystemExit("youtube-transcript-api is missing: run ./install.sh to install dependencies.")
    if proxy:
        return YouTubeTranscriptApi(proxy_config=RotatingProxyConfig(http_url=proxy, https_url=proxy))
    return YouTubeTranscriptApi()


def _note_path(output_dir: Path, video_id: str) -> Path:
    """Return the path of a video's note: ``<output_dir>/<video-id>.md``."""
    return output_dir / f"{video_id}.md"


def _remember_unavailable(manifest: dict, output_dir: Path, video_id: str, reason: str) -> None:
    """Record a video without transcript in the manifest, and save it."""
    record_unavailable(manifest, watch_url(video_id), reason)
    save_manifest(output_dir, manifest)


def _fetch_transcript(video_id: str, api, proxy: str = None):
    """Return a video's transcript and its lines, retrying through a proxy.

    Through a proxy, a block or a network failure may come from the IP of
    the moment: the video is tried up to ``PROXY_ATTEMPTS`` times. Failures
    that belong to the video are raised at once.

    Returns:
        A ``(transcript, fetched lines)`` tuple.
    """
    attempts = PROXY_ATTEMPTS if proxy else 1
    for attempt in range(1, attempts + 1):
        try:
            transcript = pick_transcript(api.list(video_id))
            return transcript, transcript.fetch()
        except (*_BLOCKING_ERRORS, ProxyError, RequestException) as exc:
            if attempt == attempts:
                raise
            print(f"  attempt {attempt}/{attempts} failed ({type(exc).__name__}), "
                  "trying again through the proxy")


def _fetch_and_write(video_id: str, output_dir: Path, manifest: dict, api, proxy: str = None) -> Path:
    """Fetch one video's transcript, write its note, record it in ``manifest``.

    The manifest is saved after the note is written, so an interrupted
    playlist run stays resumable video by video. A permanent failure is
    recorded in the manifest's ``unavailable`` section before it is raised.

    Returns:
        The path of the note written.

    Raises:
        TranscriptError: If YouTube provides no transcript for the video, or
            refuses the request.
    """
    try:
        transcript, fetched = _fetch_transcript(video_id, api, proxy)
    except _BLOCKING_ERRORS as exc:
        source = f"the proxy, {PROXY_ATTEMPTS} attempts" if proxy else f"this IP, {outgoing_ip()}"
        raise TranscriptError(f"YouTube is blocking requests from {source} ({type(exc).__name__})", blocked=True) from exc
    except _PERMANENT_ERRORS as exc:
        reason = getattr(exc, "cause", "") or type(exc).__name__
        _remember_unavailable(manifest, output_dir, video_id, reason)
        raise TranscriptError(reason, permanent=True) from exc
    except CouldNotRetrieveTranscript as exc:
        raise TranscriptError(getattr(exc, "cause", "") or type(exc).__name__) from exc
    except LookupError as exc:
        _remember_unavailable(manifest, output_dir, video_id, str(exc))
        raise TranscriptError(str(exc), permanent=True) from exc
    except ProxyError as exc:
        # No video can be fetched until the proxy answers: stop the run.
        raise SystemExit(
            "Cannot reach the proxy: check --proxy (or youtube.proxy in the config). "
            "Videos saved so far are kept."
        ) from exc
    except RequestException as exc:
        raise TranscriptError(f"network error ({type(exc).__name__})") from exc

    info = fetch_video_info(video_id, proxy=proxy)
    content = build_markdown(video_id, fetched, info, transcript.language, date.today())
    path = _note_path(output_dir, video_id)
    path.write_text(content, encoding="utf-8")

    record_page(manifest, watch_url(video_id), path.name, content, [])
    save_manifest(output_dir, manifest)

    print(f"Saved \"{info.get('title') or video_id}\" ({transcript.language}) → {path}")
    return path


def save_transcript(url: str, output_dir: Path, resume: bool = True, api=None, proxy: str = None):
    """Fetch a video's transcript and write it to ``output_dir/<id>.md``.

    Args:
        url: A YouTube video URL (any form accepted by
            :func:`extract_video_id`) or a bare video ID.
        output_dir: Directory to write into. Must already exist.
        resume: When ``True`` (the default), a video whose note is already
            in ``output_dir`` is not fetched again.
        api: A ``YouTubeTranscriptApi`` instance; one is created when
            omitted. Tests pass a stub.
        proxy: Proxy URL for every request to YouTube; ``None`` connects
            directly.

    Returns:
        The path of the Markdown file, or ``None`` when the video was
        skipped because its note is already there.

    Raises:
        SystemExit: If ``url`` is not a YouTube video, if the proxy cannot
            be reached, if
            youtube-transcript-api is not installed, or if YouTube provides
            no transcript for the video.
    """
    video_id = extract_video_id(url)
    if video_id is None:
        raise SystemExit(f"Not a YouTube video URL: {url}")

    playlist_id = _playlist_param(url)
    if playlist_id:
        print(f"Note: this video is part of a playlist; to save all of it, use "
              f"https://www.youtube.com/playlist?list={playlist_id}")

    path = _note_path(output_dir, video_id)
    if resume and path.exists():
        print(f"Already saved: {path} (use --force to fetch it again)")
        return None

    api = api or _new_api(proxy)
    print(f"Fetching transcript: {watch_url(video_id)}")
    # Always loaded, even under --force: forcing means "fetch this video
    # again", not "forget every other video recorded here".
    manifest = load_manifest(output_dir)
    try:
        return _fetch_and_write(video_id, output_dir, manifest, api, proxy)
    except TranscriptError as exc:
        if exc.blocked:
            raise SystemExit(f"No transcript for {video_id}: {exc}. {_BLOCKED_PROXY_HINT if proxy else _BLOCKED_HINT}") from exc
        raise SystemExit(f"No transcript for {video_id}: {exc}") from exc


class _SilentLogger:
    """yt-dlp logger that drops everything.

    yt-dlp prints its errors to stderr even when quiet; list_playlist
    reports them itself, once, in doublefinger's own words.
    """

    def debug(self, msg):
        pass

    info = warning = error = debug


def list_playlist(playlist_id: str, proxy: str = None):
    """Return a playlist's title and the IDs of its videos, in order.

    Reads the playlist with yt-dlp in "flat" mode: only the list is fetched,
    no video is downloaded or even opened, and YouTube's pagination is
    followed, so playlists of any length come back whole.

    Args:
        playlist_id: The ``list=`` value of the playlist URL.
        proxy: Proxy URL yt-dlp goes through; ``None`` connects directly.

    Returns:
        A ``(title, video_ids)`` tuple.

    Raises:
        SystemExit: If yt-dlp is not installed or cannot read the playlist
            (private, deleted, or a personal list such as Watch Later that
            needs a signed-in account).
    """
    if yt_dlp is None:
        raise SystemExit("yt-dlp is missing: run ./install.sh to install dependencies.")

    options = {
        "extract_flat": "in_playlist",
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "logger": _SilentLogger(),
    }
    if proxy:
        options["proxy"] = proxy
    url = f"https://www.youtube.com/playlist?list={playlist_id}"
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # yt-dlp raises DownloadError and friends
        message = str(exc).removeprefix("ERROR: ").strip()
        raise SystemExit(f"Cannot read playlist {playlist_id}: {message}") from exc

    entries = (info or {}).get("entries") or []
    ids = [entry.get("id") for entry in entries if isinstance(entry, dict)]
    return (info or {}).get("title") or playlist_id, ids


def save_playlist(
    url: str,
    output_dir: Path,
    resume: bool = True,
    max_videos: int = 0,
    api=None,
    lister=None,
    pause: float = PAUSE_SECONDS,
    proxy: str = None,
) -> dict:
    """Save the transcript of every video of a playlist, one note per video.

    Notes go to ``output_dir/<video-id>.md``, the same file a single
    ``--yt`` run on that video writes. A video whose note is already there
    is skipped, whichever playlist or single run produced it: a video found
    in several playlists is fetched once. A video listed twice in the same
    playlist is handled once.

    A video without a transcript (captions disabled, private, deleted) is
    reported and the run goes on. When that failure belongs to the video,
    it is recorded in the manifest, and later runs skip the video without
    asking YouTube again (``--force`` retries it). If YouTube starts
    refusing requests from this IP, the run stops: the videos saved so far
    stay saved, and a later run picks up where this one ended.

    Args:
        url: A playlist URL (``…/playlist?list=…``).
        output_dir: Directory to write into. Must already exist.
        resume: When ``False`` (``--force``), notes already present are
            fetched again.
        max_videos: Stop after fetching this many videos; ``0`` means no
            limit. Skipped videos do not count.
        api: A ``YouTubeTranscriptApi``; created when needed if omitted.
        lister: Function returning ``(title, video_ids)`` for a playlist
            ID; :func:`list_playlist` through ``proxy`` when omitted. Tests
            pass a stub.
        pause: Average seconds to wait between two fetches, to stay under
            YouTube's rate limit over long playlists. Each pause is drawn
            at random within +/- 50% of it (:func:`pause_duration`).
        proxy: Proxy URL for every request to YouTube; ``None`` connects
            directly.

    Returns:
        A report dict: ``title``, ``saved``, ``skipped`` (note already
        there), ``known_unavailable`` (recorded earlier as having no
        transcript, not asked again), ``failed`` (a list of
        ``(video_id, reason)`` for this run), and ``stopped`` (True when the
        run ended early because YouTube blocked it).

    Raises:
        SystemExit: If ``url`` is not a playlist URL or the playlist cannot
            be read.
    """
    playlist_id = extract_playlist_id(url)
    if playlist_id is None:
        raise SystemExit(f"Not a YouTube playlist URL: {url}")

    if lister is None:
        def lister(pid):
            return list_playlist(pid, proxy=proxy)
    title, listed = lister(playlist_id)
    video_ids = []
    for video_id in listed:
        if video_id and _VIDEO_ID_RE.match(video_id) and video_id not in video_ids:
            video_ids.append(video_id)
    total = len(video_ids)
    print(f"Playlist \"{title}\": {total} video(s) → {output_dir}")

    report = {
        "title": title,
        "saved": [],
        "skipped": [],
        "known_unavailable": [],
        "failed": [],
        "stopped": False,
    }
    manifest = load_manifest(output_dir)
    fetched = 0

    for index, video_id in enumerate(video_ids, start=1):
        if resume and _note_path(output_dir, video_id).exists():
            report["skipped"].append(video_id)
            continue
        if resume and unavailable_entry(manifest, watch_url(video_id)):
            report["known_unavailable"].append(video_id)
            continue
        if max_videos and fetched >= max_videos:
            break
        if fetched and pause:
            time.sleep(pause_duration(pause))
        fetched += 1

        api = api or _new_api(proxy)
        print(f"[{index}/{total}] {watch_url(video_id)}")
        try:
            _fetch_and_write(video_id, output_dir, manifest, api, proxy)
            report["saved"].append(video_id)
        except TranscriptError as exc:
            report["failed"].append((video_id, str(exc)))
            print(f"  no transcript: {exc}")
            if exc.blocked:
                report["stopped"] = True
                print(f"Stopping: YouTube is refusing requests from {'the proxy' if proxy else 'this IP'}. "
                      "Run the same command later; saved videos will be skipped. "
                      + (_BLOCKED_PROXY_HINT if proxy else _BLOCKED_HINT))
                break

    print(
        f"\nPlaylist \"{title}\": {len(report['saved'])} saved, "
        f"{len(report['skipped'])} already in {output_dir}, "
        f"{len(report['failed'])} without transcript."
    )
    if report["known_unavailable"]:
        print(
            f"{len(report['known_unavailable'])} video(s) skipped: recorded earlier "
            f"as having no transcript (use --force to try them again)."
        )
    return report


def save_youtube(
    url: str,
    output_dir: Path,
    resume: bool = True,
    max_videos: int = 0,
    pause: float = PAUSE_SECONDS,
    proxy: str = None,
) -> bool:
    """Save the transcript(s) behind a YouTube URL: a playlist or one video.

    A playlist URL (``…/playlist?list=…``) saves every video of it; any
    other YouTube URL saves that one video, even when it carries a
    ``list=`` parameter (it was opened from a playlist).

    ``pause`` (average seconds between two videos of a playlist) and
    ``proxy`` (a proxy URL for every request) help stay under YouTube's
    rate limit; see :func:`save_playlist`.

    Returns:
        True when everything asked for was saved or already present;
        False when at least one video of a playlist could not be saved.
    """
    if proxy:
        print(f"Through proxy {describe_proxy(proxy)}")
        print(f"Outgoing IP: {outgoing_ip(proxy)} (a rotating proxy changes it on each request)")
    else:
        print(f"Outgoing IP: {outgoing_ip()}")
    if extract_playlist_id(url):
        report = save_playlist(url, output_dir, resume=resume, max_videos=max_videos,
                               pause=pause, proxy=proxy)
        return not report["failed"]
    save_transcript(url, output_dir, resume=resume, proxy=proxy)
    return True
