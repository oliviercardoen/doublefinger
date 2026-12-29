"""YouTube transcript download for doublefinger (``crawl <url> --yt``).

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
manifest like crawled pages, so ``list`` and ``merge`` treat them alike and
a second run on the same video is skipped unless ``--force`` is given.
"""

import json
import re
from datetime import date
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlparse
from urllib.request import urlopen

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

from manifest import is_recorded, load_manifest, record_page, save_manifest
from outputs import normalize_url

# Directory, under the configured base_dir, that receives every transcript.
OUTPUT_DIR_NAME = "com.youtube"

# Transcript lines are grouped into paragraphs of about this many seconds,
# each opened by a timestamp linking back to that moment of the video.
PARAGRAPH_SECONDS = 60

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


def watch_url(video_id: str) -> str:
    """Return the canonical watch URL of a video, used as its manifest key."""
    return normalize_url(f"https://www.youtube.com/watch?v={video_id}")


def fetch_video_info(video_id: str, timeout: float = 10) -> dict:
    """Return the video's title and channel from YouTube's oEmbed endpoint.

    Args:
        video_id: The video ID.
        timeout: Seconds before the request is abandoned.

    Returns:
        A dict with ``title``, ``author_name`` and ``author_url`` when
        available. Any failure (network, private video, unexpected answer)
        yields an empty dict: the title is a nicety, not a requirement.
    """
    query = urlencode({"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"})
    try:
        with urlopen(f"{_OEMBED_URL}?{query}", timeout=timeout) as response:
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


def save_transcript(url: str, output_dir: Path, resume: bool = True, api=None):
    """Fetch a video's transcript and write it to ``output_dir/<id>.md``.

    Args:
        url: A YouTube video URL (any form accepted by
            :func:`extract_video_id`) or a bare video ID.
        output_dir: Directory to write into. Must already exist.
        resume: When ``True`` (the default), a video already recorded in
            the directory's manifest, with its file still present, is not
            fetched again.
        api: A ``YouTubeTranscriptApi`` instance; one is created when
            omitted. Tests pass a stub.

    Returns:
        The path of the Markdown file, or ``None`` when the video was
        skipped because it is already recorded.

    Raises:
        SystemExit: If ``url`` is not a YouTube video, if
            youtube-transcript-api is not installed, or if YouTube provides
            no transcript for the video.
    """
    video_id = extract_video_id(url)
    if video_id is None:
        raise SystemExit(f"Not a YouTube video URL: {url}")

    page_url = watch_url(video_id)
    filename = f"{video_id}.md"
    path = output_dir / filename

    # Always loaded, even under --force: forcing means "fetch this video
    # again", not "forget every other video recorded here".
    manifest = load_manifest(output_dir)
    if resume and is_recorded(manifest, page_url, output_dir):
        print(f"Already saved: {path} (use --force to fetch it again)")
        return None

    if api is None:
        if YouTubeTranscriptApi is None:
            raise SystemExit("youtube-transcript-api is missing: run ./install.sh to install dependencies.")
        api = YouTubeTranscriptApi()

    print(f"Fetching transcript: {page_url}")
    try:
        transcript = pick_transcript(api.list(video_id))
        fetched = transcript.fetch()
    except CouldNotRetrieveTranscript as exc:
        cause = getattr(exc, "cause", "") or type(exc).__name__
        raise SystemExit(f"No transcript for {video_id}: {cause}") from exc
    except LookupError as exc:
        raise SystemExit(f"No transcript for {video_id}: {exc}") from exc

    info = fetch_video_info(video_id)
    content = build_markdown(video_id, fetched, info, transcript.language, date.today())
    path.write_text(content, encoding="utf-8")

    record_page(manifest, page_url, filename, content, [])
    save_manifest(output_dir, manifest)

    print(f"Saved \"{info.get('title') or video_id}\" ({transcript.language}) → {path}")
    return path
