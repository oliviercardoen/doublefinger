"""Per-directory crawl manifest for doublefinger.

Every output directory carries a ``.doublefinger.json`` manifest recording,
for each page written: the Markdown file it produced, a SHA-256 of that
content, the crawl timestamp, and the internal links that were followed
from it.

The stored links are what make ``--resume`` useful. A page already in the
manifest is not re-fetched, but its recorded links are pushed back onto the
crawl queue, so the frontier survives across runs and only genuinely new
URLs cost a request.

The content hashes are also what a future ``merge`` command needs to spot
identical pages across two output directories.

A separate ``unavailable`` section records URLs that were tried and gave
nothing to save — YouTube videos without a transcript — with the reason and
the date. They are not pages: no file exists for them, so ``list``, ``merge``
and crawl resumption never mistake them for saved content. It only lets a
later run skip them instead of asking again.

A ``duplicates`` section records URLs whose page had the same text as a page
already saved (a redirection, an error page served for any address), with
the URL of the page kept. No file exists for them either.

A missing manifest is normal (first crawl); a corrupt one is reported as a
warning and treated as empty, never as a fatal error.
"""

import hashlib
import json
import os
import re
import warnings
from datetime import datetime
from pathlib import Path

MANIFEST_NAME = ".doublefinger.json"
MANIFEST_VERSION = 1


def manifest_path(output_dir: Path) -> Path:
    """Return the manifest file path for a given output directory."""
    return output_dir / MANIFEST_NAME


def new_manifest() -> dict:
    """Return an empty manifest structure."""
    return {"version": MANIFEST_VERSION, "pages": {}, "unavailable": {}, "duplicates": {}}


def load_manifest(output_dir: Path) -> dict:
    """Load the manifest stored in ``output_dir``, or return an empty one.

    Args:
        output_dir: Directory that may contain a ``.doublefinger.json``.

    Returns:
        The parsed manifest dict. An absent file yields an empty manifest.
        A file that cannot be parsed, or whose shape is not recognised,
        emits a :class:`UserWarning` and also yields an empty manifest —
        a damaged manifest costs a full re-crawl, never a crash.
    """
    path = manifest_path(output_dir)
    if not path.exists():
        return new_manifest()

    try:
        with open(path, "rb") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        warnings.warn(
            f"Ignoring unreadable manifest {path}: {exc}", UserWarning, stacklevel=2
        )
        return new_manifest()

    if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
        warnings.warn(
            f"Ignoring malformed manifest {path}", UserWarning, stacklevel=2
        )
        return new_manifest()

    data.setdefault("version", MANIFEST_VERSION)
    # Absent from manifests written before they existed; a damaged section
    # costs one more request per URL, never the pages.
    for section in ("unavailable", "duplicates"):
        if not isinstance(data.get(section), dict):
            data[section] = {}
    return data


def save_manifest(output_dir: Path, manifest: dict) -> None:
    """Write the manifest to ``output_dir`` atomically.

    The manifest is written to a temporary file in the same directory and
    then renamed over the target, so an interrupted crawl can never leave a
    half-written manifest behind.

    Args:
        output_dir: Directory to write the manifest into.
        manifest: The manifest dict to serialise.
    """
    path = manifest_path(output_dir)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, sort_keys=True)
    os.replace(tmp, path)


def content_hash(text: str) -> str:
    """Return the SHA-256 hex digest of ``text`` (UTF-8 encoded)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# A Markdown image, and the target of a Markdown link. Targets may hold one
# level of parentheses, as in ".../Server_Side_Request_Forgery_(SSRF)".
_IMAGE = re.compile(r"!\[([^\]]*)\]\(((?:[^()]|\([^()]*\))*)\)")
_LINK_TARGET = re.compile(r"\]\((?:[^()]|\([^()]*\))*\)")


def text_hash(markdown: str):
    """Return a hash of the text a page shows, or ``None`` if it shows none.

    Link targets are left out: the same page served at two addresses often
    differs only by them (``[Skip to content](<this page>#main)``). Image
    targets are kept, so two pages made of different images stay distinct.
    Blank pages have no hash, since being empty does not make them the same.
    """
    text = _IMAGE.sub(r"<\1 \2>", markdown)
    text = " ".join(_LINK_TARGET.sub("]", text).split())
    return content_hash(text) if text else None


def file_hash(path: Path) -> str:
    """Return the SHA-256 hex digest of a file's bytes.

    Because pages are written as UTF-8, this matches
    :func:`content_hash` of the Markdown that produced the file — but it is
    computed from disk, so it stays correct for files doublefinger did not
    write, or that were edited afterwards.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def record_page(
    manifest: dict, url: str, filename: str, content: str, links: list
) -> None:
    """Add or replace the manifest entry for a crawled page.

    Args:
        manifest: The manifest dict to mutate.
        url: Normalized URL of the page, used as the entry key.
        filename: Name of the Markdown file written for this page.
        content: The Markdown that was written, hashed for later comparison.
        links: Normalized internal links followed from this page.
    """
    manifest["pages"][url] = {
        "file": filename,
        "sha256": content_hash(content),
        "text_sha256": text_hash(content),
        "crawled_at": datetime.now().isoformat(timespec="seconds"),
        "links": list(links),
    }
    # Content was saved after all: whatever failed before no longer applies.
    manifest.setdefault("unavailable", {}).pop(url, None)
    manifest.setdefault("duplicates", {}).pop(url, None)


def is_recorded(manifest: dict, url: str, output_dir: Path) -> bool:
    """Return True if ``url`` was crawled before and its file is still present.

    A manifest entry whose Markdown file has since been deleted does not
    count as recorded, so removing a file from the output directory is
    enough to make the next resumed crawl fetch that page again.

    Args:
        manifest: The manifest dict to look in.
        url: Normalized URL to check.
        output_dir: Directory the manifest belongs to.
    """
    entry = manifest["pages"].get(url)
    if not isinstance(entry, dict):
        return False
    filename = entry.get("file")
    if not filename:
        return False
    return (output_dir / filename).exists()


def recorded_links(manifest: dict, url: str) -> list:
    """Return the internal links recorded for ``url``, or an empty list.

    Entries written by an older version of doublefinger may have no
    ``links`` key; those simply yield no frontier to restore.
    """
    entry = manifest["pages"].get(url)
    if not isinstance(entry, dict):
        return []
    links = entry.get("links")
    return links if isinstance(links, list) else []


def record_unavailable(manifest: dict, url: str, reason: str) -> None:
    """Record that ``url`` was tried and had nothing to save.

    Args:
        manifest: The manifest dict to mutate.
        url: Normalized URL that was tried.
        reason: Why nothing was saved, as reported to the user.
    """
    manifest.setdefault("unavailable", {})[url] = {
        "reason": reason,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def unavailable_entry(manifest: dict, url: str):
    """Return the ``unavailable`` record for ``url`` (reason, date), or ``None``."""
    entry = manifest.get("unavailable", {}).get(url)
    return entry if isinstance(entry, dict) else None


def saved_texts(manifest: dict, output_dir: Path) -> dict:
    """Map the text hash of every saved page to its URL.

    Pages recorded before text hashes existed are hashed from their file.
    Entries whose file is gone are left out: nothing is saved for them.
    """
    texts = {}
    for url, entry in manifest["pages"].items():
        if not is_recorded(manifest, url, output_dir):
            continue
        digest = entry.get("text_sha256")
        if digest is None:
            path = output_dir / entry["file"]
            digest = text_hash(path.read_text(encoding="utf-8", errors="replace"))
        if digest:
            texts.setdefault(digest, url)
    return texts


def record_duplicate(manifest: dict, url: str, original: str) -> None:
    """Record that ``url`` shows the same text as the saved page ``original``."""
    manifest["pages"].pop(url, None)
    manifest.setdefault("duplicates", {})[url] = {
        "duplicate_of": original,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
    }


def is_duplicate(manifest: dict, url: str, output_dir: Path) -> bool:
    """Return True if ``url`` is a known duplicate of a page still saved."""
    entry = manifest.get("duplicates", {}).get(url)
    if not isinstance(entry, dict):
        return False
    return is_recorded(manifest, entry.get("duplicate_of"), output_dir)
