import argparse
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

VIDEO_ID = "dQw4w9WgXcQ"


def _snippet(text, start):
    return SimpleNamespace(text=text, start=start, duration=2.0)


def _track(code, language, generated, snippets=()):
    return SimpleNamespace(
        language_code=code,
        language=language,
        is_generated=generated,
        fetch=lambda: list(snippets),
    )


class _StubApi:
    """Stands in for YouTubeTranscriptApi: no network, call count recorded."""

    def __init__(self, tracks):
        self.tracks = tracks
        self.calls = 0

    def list(self, video_id):
        self.calls += 1
        return list(self.tracks)


class TestExtractVideoId(unittest.TestCase):
    def _extract(self, url):
        from youtube import extract_video_id
        return extract_video_id(url)

    def test_watch_url(self):
        self.assertEqual(self._extract(f"https://www.youtube.com/watch?v={VIDEO_ID}"), VIDEO_ID)

    def test_watch_url_with_extra_parameters(self):
        url = f"https://www.youtube.com/watch?list=PL123&v={VIDEO_ID}&t=42s"
        self.assertEqual(self._extract(url), VIDEO_ID)

    def test_short_link(self):
        self.assertEqual(self._extract(f"https://youtu.be/{VIDEO_ID}?si=abc"), VIDEO_ID)

    def test_shorts_live_and_embed_paths(self):
        for prefix in ("shorts", "live", "embed"):
            with self.subTest(prefix=prefix):
                url = f"https://www.youtube.com/{prefix}/{VIDEO_ID}"
                self.assertEqual(self._extract(url), VIDEO_ID)

    def test_mobile_host(self):
        self.assertEqual(self._extract(f"https://m.youtube.com/watch?v={VIDEO_ID}"), VIDEO_ID)

    def test_bare_video_id(self):
        self.assertEqual(self._extract(VIDEO_ID), VIDEO_ID)

    def test_case_is_preserved(self):
        self.assertEqual(self._extract("https://youtu.be/AbCdEfGhIjK"), "AbCdEfGhIjK")

    def test_non_youtube_url_is_rejected(self):
        self.assertIsNone(self._extract(f"https://example.com/watch?v={VIDEO_ID}"))

    def test_channel_url_is_rejected(self):
        self.assertIsNone(self._extract("https://www.youtube.com/@RickAstleyYT"))

    def test_malformed_id_is_rejected(self):
        self.assertIsNone(self._extract("https://www.youtube.com/watch?v=short"))


class TestPickTranscript(unittest.TestCase):
    def _pick(self, tracks):
        from youtube import pick_transcript
        return pick_transcript(tracks)

    def test_manual_track_in_spoken_language_wins(self):
        tracks = [
            _track("de", "German", False),
            _track("en", "English", False),
            _track("en", "English (auto-generated)", True),
        ]
        self.assertEqual(self._pick(tracks).language, "English")

    def test_regional_variant_matches_spoken_language(self):
        tracks = [_track("fr-FR", "French (France)", False), _track("fr", "French (auto-generated)", True)]
        self.assertEqual(self._pick(tracks).language, "French (France)")

    def test_generated_track_used_when_no_manual_one_matches(self):
        tracks = [_track("de", "German", False), _track("fr", "French (auto-generated)", True)]
        self.assertEqual(self._pick(tracks).language, "French (auto-generated)")

    def test_first_manual_track_without_generated_one(self):
        tracks = [_track("es", "Spanish", False), _track("en", "English", False)]
        self.assertEqual(self._pick(tracks).language, "Spanish")

    def test_empty_list_raises(self):
        with self.assertRaises(LookupError):
            self._pick([])


class TestBuildMarkdown(unittest.TestCase):
    def _build(self, snippets, info=None, **kwargs):
        from youtube import build_markdown
        return build_markdown(
            VIDEO_ID, snippets, info or {}, "English", date(2026, 12, 29), **kwargs
        )

    def test_header_with_title_channel_language_and_date(self):
        info = {"title": "A Talk", "author_name": "Someone", "author_url": "https://www.youtube.com/@someone"}
        md = self._build([_snippet("hello", 0)], info)
        self.assertTrue(md.startswith("# A Talk\n"))
        self.assertIn(f"- **Video:** <https://www.youtube.com/watch?v={VIDEO_ID}>", md)
        self.assertIn("- **Channel:** [Someone](https://www.youtube.com/@someone)", md)
        self.assertIn("- **Transcript:** English", md)
        self.assertIn("- **Fetched:** 2026-12-29", md)

    def test_title_falls_back_to_video_id(self):
        md = self._build([_snippet("hello", 0)])
        self.assertTrue(md.startswith(f"# {VIDEO_ID}\n"))
        self.assertNotIn("Channel", md)

    def test_snippets_grouped_into_timestamped_paragraphs(self):
        snippets = [_snippet("one", 0), _snippet("two", 30), _snippet("three", 61), _snippet("four", 3725)]
        md = self._build(snippets, paragraph_seconds=60)
        self.assertIn(f"[0:00](https://www.youtube.com/watch?v={VIDEO_ID}&t=0s) one two\n", md)
        self.assertIn(f"[1:01](https://www.youtube.com/watch?v={VIDEO_ID}&t=61s) three\n", md)
        self.assertIn(f"[1:02:05](https://www.youtube.com/watch?v={VIDEO_ID}&t=3725s) four\n", md)

    def test_caption_line_breaks_and_empty_snippets_removed(self):
        md = self._build([_snippet("never gonna\ngive you up", 0), _snippet("  ", 1)])
        self.assertIn(") never gonna give you up\n", md)


class TestFetchVideoInfo(unittest.TestCase):
    def test_returns_title_and_channel(self):
        from youtube import fetch_video_info
        payload = json.dumps({"title": "T", "author_name": "A", "author_url": "U", "type": "video"})
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = payload.encode()
        with mock.patch("youtube.urlopen", return_value=response):
            self.assertEqual(fetch_video_info(VIDEO_ID), {"title": "T", "author_name": "A", "author_url": "U"})

    def test_failure_yields_empty_dict(self):
        from urllib.error import URLError
        from youtube import fetch_video_info
        with mock.patch("youtube.urlopen", side_effect=URLError("offline")):
            self.assertEqual(fetch_video_info(VIDEO_ID), {})


class TestSaveTranscript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        patcher = mock.patch("youtube.fetch_video_info", return_value={"title": "A Talk"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def _api(self):
        return _StubApi([_track("en", "English (auto-generated)", True, [_snippet("hello", 0)])])

    def _save(self, url=f"https://youtu.be/{VIDEO_ID}", **kwargs):
        from youtube import save_transcript
        with mock.patch("builtins.print"):
            return save_transcript(url, self.dir, **kwargs)

    def test_writes_file_named_after_video_id(self):
        path = self._save(api=self._api())
        self.assertEqual(path, self.dir / f"{VIDEO_ID}.md")
        content = path.read_text(encoding="utf-8")
        self.assertIn("# A Talk", content)
        self.assertIn("hello", content)

    def test_recorded_in_manifest_under_watch_url(self):
        from manifest import load_manifest
        self._save(api=self._api())
        entry = load_manifest(self.dir)["pages"][f"https://www.youtube.com/watch?v={VIDEO_ID}"]
        self.assertEqual(entry["file"], f"{VIDEO_ID}.md")
        self.assertEqual(entry["links"], [])

    def test_second_run_is_skipped(self):
        api = self._api()
        self._save(api=api)
        self.assertIsNone(self._save(api=api))
        self.assertEqual(api.calls, 1)

    def test_force_fetches_again_and_keeps_other_videos(self):
        from manifest import load_manifest
        api = self._api()
        self._save(api=api)
        self._save(url="https://youtu.be/AbCdEfGhIjK", api=api)
        self._save(api=api, resume=False)
        self.assertEqual(api.calls, 3)
        self.assertEqual(len(load_manifest(self.dir)["pages"]), 2)

    def test_non_youtube_url_exits(self):
        with self.assertRaises(SystemExit):
            self._save(url="https://example.com/page", api=self._api())

    def test_missing_transcript_exits_with_cause(self):
        import youtube

        class NoCaptions(youtube.CouldNotRetrieveTranscript):
            cause = "Subtitles are disabled for this video"

            def __init__(self):
                Exception.__init__(self)

        class FailingApi:
            def list(self, video_id):
                raise NoCaptions()

        with self.assertRaises(SystemExit) as ctx:
            self._save(api=FailingApi())
        self.assertIn("Subtitles are disabled", str(ctx.exception.code))
        self.assertFalse((self.dir / f"{VIDEO_ID}.md").exists())


class TestYoutubeCli(unittest.TestCase):
    def _parse(self, argv):
        from doublefinger import build_parser
        return build_parser().parse_args(argv)

    def test_yt_flag_parsed(self):
        args = self._parse(["crawl", f"https://youtu.be/{VIDEO_ID}", "--yt"])
        self.assertTrue(args.yt)

    def test_yt_flag_off_by_default(self):
        self.assertFalse(self._parse(["crawl", "https://example.com"]).yt)

    def test_transcript_lands_in_com_youtube_under_base_dir(self):
        from doublefinger import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", f"https://youtu.be/{VIDEO_ID}", "--yt"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.save_transcript") as save:
                cmd_crawl(args, cfg)
            url, output_dir = save.call_args.args
            self.assertEqual(output_dir, Path(tmp) / "com.youtube")
            self.assertTrue(output_dir.is_dir())
            self.assertTrue(save.call_args.kwargs["resume"])

    def test_output_dir_overrides_com_youtube(self):
        from doublefinger import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "talks"
            args = self._parse(["crawl", VIDEO_ID, "--yt", "--output-dir", str(custom), "--force"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.save_transcript") as save:
                cmd_crawl(args, cfg)
            self.assertEqual(save.call_args.args[1], custom)
            self.assertFalse(save.call_args.kwargs["resume"])

    def test_crawl_only_flags_reported_as_ignored(self):
        from doublefinger import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", VIDEO_ID, "--yt", "--browser", "--wait", "3"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.save_transcript"), \
                 mock.patch("sys.stderr", new_callable=lambda: __import__("io").StringIO()) as err:
                cmd_crawl(args, cfg)
            self.assertIn("--browser, --wait ignored with --yt", err.getvalue())


if __name__ == "__main__":
    unittest.main()
