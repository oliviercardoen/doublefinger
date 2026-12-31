"""doublefinger — CLI entry point.

Exposes three sub-commands via argparse (stdlib only):

    crawl   Crawl a website and save pages as Markdown files.
    list    List all existing crawl output directories.
    merge   Merge several crawl directories into one, de-duplicating pages.

Usage::

    doublefinger crawl <url> [options]
    doublefinger crawl <youtube-video-or-playlist-url> --yt
    doublefinger list
    doublefinger merge <dir> [<dir> ...] --into <dest>

``doublefinger`` is the console script declared in ``pyproject.toml``;
``python -m doublefinger`` runs the same :func:`main`.
"""

import argparse
import asyncio
import re
import sys
from pathlib import Path

from .config import ConfigError, load_config, apply_overrides
from .crawler import derive_match_pattern, crawl_site
from .merge import merge_outputs, resolve_output_dir
from .outputs import derive_output_name, ensure_output_dir, list_outputs
from .youtube import OUTPUT_DIR_NAME as YOUTUBE_DIR_NAME, save_youtube, validate_proxy

from . import __version__


def cmd_crawl(args: argparse.Namespace, cfg: dict) -> None:
    """Execute the ``crawl`` sub-command.

    Resolves the match pattern and output directory from CLI flags and
    config, creates the output directory, then delegates to
    :func:`crawler.crawl_site` via ``asyncio.run``.

    Resuming is the default: pages already recorded in the output
    directory's manifest are skipped unless ``--force`` was given.

    Args:
        args: Parsed CLI arguments (from :func:`build_parser`).
        cfg: Effective configuration dict (overrides already applied).
    """
    if args.yt:
        cmd_youtube(args, cfg)
        return

    youtube_only = [flag for flag, used in (("--pause", args.pause is not None),
                                            ("--proxy", args.proxy is not None)) if used]
    if youtube_only:
        print(f"Note: {', '.join(youtube_only)} only apply with --yt, ignored", file=sys.stderr)

    match_pattern = args.match or derive_match_pattern(args.url)

    output_base = Path(cfg["output"]["base_dir"])
    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        output_dir = output_base / derive_output_name(args.url)

    ensure_output_dir(output_dir)

    max_pages = args.max_pages if args.max_pages is not None else cfg["crawl"]["default_max_pages"]

    asyncio.run(
        crawl_site(
            seed_url=args.url,
            match_pattern=match_pattern,
            max_pages=max_pages,
            output_dir=output_dir,
            use_browser=args.browser,
            no_cache=args.no_cache,
            wait=args.wait,
            resume=not args.force,
            exclude=args.exclude,
            lang=args.lang,
        )
    )


def cmd_youtube(args: argparse.Namespace, cfg: dict) -> None:
    """Execute ``crawl <url> --yt``: save YouTube transcripts.

    A video URL saves that video; a playlist URL saves every video of the
    playlist. Each transcript goes to ``<base_dir>/com.youtube/<video-id>.md``,
    or into ``--output-dir`` when given. A video whose note is already
    there is skipped unless ``--force`` was given, so videos shared by
    several playlists are fetched once.

    ``--max-pages`` caps the number of videos fetched from a playlist.
    ``--pause`` and ``--proxy`` override ``youtube.pause`` and
    ``youtube.proxy`` from the config file; an empty ``--proxy ""``
    disables a proxy set in the config.
    Flags that only make sense for crawling a site (``--match``,
    ``--exclude``, ``--lang``, ``--browser``, ``--no-cache``, ``--wait``)
    are ignored, with a notice.

    Exits with status 1 when a video of a playlist could not be saved.

    Args:
        args: Parsed CLI arguments (from :func:`build_parser`).
        cfg: Effective configuration dict (overrides already applied).
    """
    ignored = [
        flag
        for flag, used in (
            ("--match", args.match),
            ("--exclude", args.exclude),
            ("--lang", args.lang),
            ("--browser", args.browser),
            ("--no-cache", args.no_cache),
            ("--wait", args.wait),
        )
        if used
    ]
    if ignored:
        print(f"Note: {', '.join(ignored)} ignored with --yt", file=sys.stderr)

    if args.output_dir:
        output_dir = Path(args.output_dir)
    else:
        output_dir = Path(cfg["output"]["base_dir"]) / YOUTUBE_DIR_NAME

    ensure_output_dir(output_dir)
    max_videos = args.max_pages if args.max_pages is not None else cfg["crawl"]["default_max_pages"]
    youtube_cfg = cfg.get("youtube", {})
    pause = args.pause if args.pause is not None else youtube_cfg.get("pause", 3.0)
    proxy = args.proxy if args.proxy is not None else youtube_cfg.get("proxy", "")
    if proxy:
        try:
            validate_proxy(proxy)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
    if not save_youtube(args.url, output_dir, resume=not args.force, max_videos=max_videos,
                        pause=pause, proxy=proxy or None):
        sys.exit(1)


def cmd_list(args: argparse.Namespace, cfg: dict) -> None:
    """Execute the ``list`` sub-command.

    Prints a formatted table of all crawl output directories found under
    ``cfg["output"]["base_dir"]``, including file count, human-readable
    total size, and last modification date.

    Args:
        args: Parsed CLI arguments (unused, kept for uniform signature).
        cfg: Effective configuration dict.
    """
    base_dir = Path(cfg["output"]["base_dir"])
    entries = list_outputs(base_dir)

    if not entries:
        print(f"No crawl outputs found in {base_dir}")
        return

    print(f"{'Directory':<45} {'Files':>6} {'Size':>10} {'Last Modified'}")
    print("-" * 80)
    for e in entries:
        size_str = _human_size(e["total_size"])
        print(f"{e['name']:<45} {e['file_count']:>6} {size_str:>10} {e['last_modified']}")


def cmd_merge(args: argparse.Namespace, cfg: dict) -> None:
    """Execute the ``merge`` sub-command.

    Resolves each source and the destination against the configured
    ``base_dir``, delegates to :func:`merge.merge_outputs`, then prints what
    was copied, de-duplicated, renamed, or superseded.

    Args:
        args: Parsed CLI arguments (from :func:`build_parser`).
        cfg: Effective configuration dict.
    """
    base_dir = Path(cfg["output"]["base_dir"])
    sources = [resolve_output_dir(name, base_dir) for name in args.sources]
    dest = resolve_output_dir(args.into, base_dir)

    report = merge_outputs(sources, dest, dry_run=args.dry_run)

    for label in report["copied"]:
        print(f"  copy      {label}")
    for original, new_name in report["renamed"]:
        print(f"  rename    {original} → {new_name} (filename already taken)")
    for label in report["replaced_older"]:
        print(f"  replace   {label}")
    for label in report["kept_newer"]:
        print(f"  keep      {label}")
    for label in report["skipped_identical"]:
        print(f"  duplicate {label}")

    prefix = "Would merge" if args.dry_run else "Merged"
    print(
        f"\n{prefix} {len(sources)} director{'y' if len(sources) == 1 else 'ies'} "
        f"into {dest}: {report['total_pages']} page(s), "
        f"{len(report['copied'])} copied, "
        f"{len(report['skipped_identical'])} duplicate(s) skipped."
    )
    if args.dry_run:
        print("Nothing was written (--dry-run).")


def _human_size(size: int) -> str:
    """Convert a byte count to a human-readable string (B, KB, MB, GB, TB).

    Args:
        size: File size in bytes.

    Returns:
        A string such as ``"1.4KB"`` or ``"23.0MB"``.
    """
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}TB"


def _non_negative_float(value: str) -> float:
    """Argparse type function that accepts only non-negative numbers of seconds.

    Raises:
        argparse.ArgumentTypeError: If ``value`` is not a number, or is negative.
    """
    try:
        fvalue = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number of seconds")
    if fvalue < 0 or fvalue != fvalue or fvalue == float("inf"):
        raise argparse.ArgumentTypeError(f"{value!r} must be a finite number >= 0")
    return fvalue


def _proxy_url(value: str) -> str:
    """Argparse type function for ``--proxy``: a proxy URL, or "" for none."""
    if value == "":
        return value
    try:
        return validate_proxy(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc))


def _non_negative_int(value: str) -> int:
    """Argparse type function that accepts only non-negative integers.

    Args:
        value: Raw string value from the command line.

    Returns:
        The parsed integer.

    Raises:
        argparse.ArgumentTypeError: If ``value`` parses to a negative integer.
    """
    try:
        ivalue = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a valid integer")
    if ivalue < 0:
        raise argparse.ArgumentTypeError(f"--wait must be >= 0, got {ivalue}")
    return ivalue


def _language(value: str) -> str:
    """Argparse type function for a language such as ``en`` or ``pt-BR``.

    Raises:
        argparse.ArgumentTypeError: If ``value`` is not a language code.
    """
    if not re.fullmatch(r"[A-Za-z]{2}([-_]([A-Za-z]{2}|[A-Za-z]{4}|[0-9]{3}))?", value):
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a language code (expected e.g. en or pt-br)"
        )
    return value.lower().replace("_", "-")


def build_parser() -> argparse.ArgumentParser:
    """Build and return the top-level argument parser.

    Defines the ``crawl`` and ``list`` sub-commands with all their
    arguments and help strings.

    Returns:
        A fully configured :class:`argparse.ArgumentParser` instance.
    """
    parser = argparse.ArgumentParser(
        prog="doublefinger",
        description="CLI wrapper around Crawl4AI — crawl websites to clean Markdown.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    crawl_p = subparsers.add_parser("crawl", help="Crawl a website")
    crawl_p.add_argument("url", help="Seed URL to start crawling from")
    crawl_p.add_argument(
        "--yt",
        action="store_true",
        help=(
            "Treat the URL as a YouTube video or playlist: save each "
            "video's transcript as com.youtube/<video-id>.md instead of "
            "crawling. With a playlist, --max-pages caps the videos fetched"
        ),
    )
    crawl_p.add_argument("--match", help="URL glob pattern to follow links")
    crawl_p.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="PATTERN",
        help="URL glob pattern never to crawl. Can be given several times",
    )
    crawl_p.add_argument(
        "--lang",
        type=_language,
        metavar="CODE",
        help=(
            "Keep one language (e.g. en): skip URLs that name another one, "
            "such as /fr/ or ?lang=de"
        ),
    )
    crawl_p.add_argument("--max-pages", type=int, default=None, dest="max_pages",
                         help="Maximum number of pages to crawl (0 = unlimited)")
    crawl_p.add_argument("-o", "--output-dir", dest="output_dir", metavar="PATH",
                         help=(
                             "Write the files directly into PATH (default: a directory "
                             "named after the site, in the current directory unless "
                             "base_dir is set in the config file)"
                         ))
    crawl_p.add_argument("--browser", action="store_true",
                         help="Force Playwright headless browser mode")
    crawl_p.add_argument("--no-cache", action="store_true", dest="no_cache",
                         help="Disable Crawl4AI's built-in cache")
    crawl_p.add_argument(
        "--wait",
        type=_non_negative_int,
        default=0,
        metavar="SECONDS",
        help=(
            "Seconds to wait after page load before extracting content. "
            "Use with --browser for JavaScript-heavy pages (default: 0)"
        ),
    )

    crawl_p.add_argument(
        "--pause",
        type=_non_negative_float,
        default=None,
        metavar="SECONDS",
        help=(
            "With --yt and a playlist: average seconds between two videos, "
            "varied at random by +/- 50%% (default: youtube.pause from the "
            "config, 3)"
        ),
    )
    crawl_p.add_argument(
        "--proxy",
        type=_proxy_url,
        default=None,
        metavar="URL",
        help=(
            "With --yt: send every request to YouTube through this proxy, "
            "http://[user:password@]host:port (default: youtube.proxy from "
            "the config; \"\" for none)"
        ),
    )

    resume_group = crawl_p.add_mutually_exclusive_group()
    resume_group.add_argument(
        "--resume",
        action="store_true",
        help=(
            "Skip pages already recorded in the output directory's manifest "
            "and only fetch new ones (default)"
        ),
    )
    resume_group.add_argument(
        "--force",
        action="store_true",
        help="Re-crawl every page and rebuild the manifest from scratch",
    )

    subparsers.add_parser("list", help="List crawl output directories")

    merge_p = subparsers.add_parser(
        "merge",
        help="Merge crawl directories into one, de-duplicating pages",
    )
    merge_p.add_argument(
        "sources",
        nargs="+",
        metavar="DIR",
        help=(
            "Crawl directories to merge, as names shown by `list` or as paths. "
            "Processed in order: the first one wins ties."
        ),
    )
    merge_p.add_argument(
        "--into",
        required=True,
        metavar="DEST",
        help="Destination directory, as a name or a path. Created if missing",
    )
    merge_p.add_argument(
        "--dry-run",
        action="store_true",
        dest="dry_run",
        help="Report what would be merged without writing anything",
    )

    return parser


def main() -> None:
    """Parse CLI arguments, load config, apply overrides, and dispatch to a sub-command.

    Exits with status 1 if no sub-command is given or if the config file
    is malformed.
    """
    parser = build_parser()
    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(1)

    try:
        cfg = load_config()
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    # Collect only the CLI flags that were explicitly provided so that
    # apply_overrides does not stomp on config defaults unnecessarily.
    overrides = {}
    if hasattr(args, "output_dir") and args.output_dir:
        overrides["output_dir"] = args.output_dir
    if hasattr(args, "max_pages") and args.max_pages is not None:
        overrides["max_pages"] = args.max_pages
    cfg = apply_overrides(cfg, **overrides)

    if args.command == "crawl":
        cmd_crawl(args, cfg)
    elif args.command == "list":
        cmd_list(args, cfg)
    elif args.command == "merge":
        cmd_merge(args, cfg)


if __name__ == "__main__":
    main()
