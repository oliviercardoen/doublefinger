import argparse
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

VIDEO_ID = "dQw4w9WgXcQ"

_ip_patcher = mock.patch("doublefinger.youtube.outgoing_ip", return_value="192.0.2.7")


def setUpModule():
    """Keep the outgoing IP lookup off the network."""
    from doublefinger import youtube
    global real_outgoing_ip
    real_outgoing_ip = youtube.outgoing_ip
    _ip_patcher.start()


def tearDownModule():
    _ip_patcher.stop()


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
        from doublefinger.youtube import extract_video_id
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
        from doublefinger.youtube import pick_transcript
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
        from doublefinger.youtube import build_markdown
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
        from doublefinger.youtube import fetch_video_info
        payload = json.dumps({"title": "T", "author_name": "A", "author_url": "U", "type": "video"})
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = payload.encode()
        with mock.patch("doublefinger.youtube.urlopen", return_value=response):
            self.assertEqual(fetch_video_info(VIDEO_ID), {"title": "T", "author_name": "A", "author_url": "U"})

    def test_failure_yields_empty_dict(self):
        from urllib.error import URLError
        from doublefinger.youtube import fetch_video_info
        with mock.patch("doublefinger.youtube.urlopen", side_effect=URLError("offline")):
            self.assertEqual(fetch_video_info(VIDEO_ID), {})


class TestSaveTranscript(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        patcher = mock.patch("doublefinger.youtube.fetch_video_info", return_value={"title": "A Talk"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def _api(self):
        return _StubApi([_track("en", "English (auto-generated)", True, [_snippet("hello", 0)])])

    def _save(self, url=f"https://youtu.be/{VIDEO_ID}", **kwargs):
        from doublefinger.youtube import save_transcript
        with mock.patch("builtins.print"):
            return save_transcript(url, self.dir, **kwargs)

    def test_writes_file_named_after_video_id(self):
        path = self._save(api=self._api())
        self.assertEqual(path, self.dir / f"{VIDEO_ID}.md")
        content = path.read_text(encoding="utf-8")
        self.assertIn("# A Talk", content)
        self.assertIn("hello", content)

    def test_recorded_in_manifest_under_watch_url(self):
        from doublefinger.manifest import load_manifest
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
        from doublefinger.manifest import load_manifest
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
        from doublefinger import youtube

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
        from doublefinger.cli import build_parser
        return build_parser().parse_args(argv)

    def test_yt_flag_parsed(self):
        args = self._parse(["crawl", f"https://youtu.be/{VIDEO_ID}", "--yt"])
        self.assertTrue(args.yt)

    def test_yt_flag_off_by_default(self):
        self.assertFalse(self._parse(["crawl", "https://example.com"]).yt)

    def test_transcript_lands_in_com_youtube_under_base_dir(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", f"https://youtu.be/{VIDEO_ID}", "--yt"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True) as save:
                cmd_crawl(args, cfg)
            url, output_dir = save.call_args.args
            self.assertEqual(output_dir, Path(tmp) / "com.youtube")
            self.assertTrue(output_dir.is_dir())
            self.assertTrue(save.call_args.kwargs["resume"])
            self.assertEqual(save.call_args.kwargs["max_videos"], 0)

    def test_output_dir_overrides_com_youtube(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "talks"
            args = self._parse(["crawl", VIDEO_ID, "--yt", "--output-dir", str(custom), "--force"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True) as save:
                cmd_crawl(args, cfg)
            self.assertEqual(save.call_args.args[1], custom)
            self.assertFalse(save.call_args.kwargs["resume"])

    def test_crawl_only_flags_reported_as_ignored(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", VIDEO_ID, "--yt", "--browser", "--wait", "3"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True), \
                 mock.patch("sys.stderr", new_callable=lambda: __import__("io").StringIO()) as err:
                cmd_crawl(args, cfg)
            self.assertIn("--browser, --wait ignored with --yt", err.getvalue())


    def test_max_pages_caps_playlist_videos(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", PLAYLIST_URL, "--yt", "--max-pages", "5"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True) as save:
                cmd_crawl(args, cfg)
            self.assertEqual(save.call_args.kwargs["max_videos"], 5)

    def test_incomplete_playlist_exits_with_status_1(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", PLAYLIST_URL, "--yt"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=False):
                with self.assertRaises(SystemExit) as ctx:
                    cmd_crawl(args, cfg)
            self.assertEqual(ctx.exception.code, 1)

    def test_pause_and_proxy_default_to_the_config(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", PLAYLIST_URL, "--yt"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0},
                   "youtube": {"pause": 7.0, "proxy": "http://u:p@proxy.example:3128"}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True) as save:
                cmd_crawl(args, cfg)
            self.assertEqual(save.call_args.kwargs["pause"], 7.0)
            self.assertEqual(save.call_args.kwargs["proxy"], "http://u:p@proxy.example:3128")

    def test_pause_and_proxy_flags_override_the_config(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", PLAYLIST_URL, "--yt", "--pause", "10",
                                "--proxy", "http://other.example:8080"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0},
                   "youtube": {"pause": 3.0, "proxy": "http://proxy.example:3128"}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True) as save:
                cmd_crawl(args, cfg)
            self.assertEqual(save.call_args.kwargs["pause"], 10.0)
            self.assertEqual(save.call_args.kwargs["proxy"], "http://other.example:8080")

    def test_empty_proxy_flag_disables_the_config_proxy(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", PLAYLIST_URL, "--yt", "--proxy", ""])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0},
                   "youtube": {"pause": 3.0, "proxy": "http://proxy.example:3128"}}
            with mock.patch("doublefinger.cli.save_youtube", return_value=True) as save:
                cmd_crawl(args, cfg)
            self.assertIsNone(save.call_args.kwargs["proxy"])

    def test_bad_pause_or_proxy_rejected(self):
        for argv in (["--pause", "-1"], ["--pause", "abc"], ["--proxy", "proxy.example:8080"],
                     ["--proxy", "socks5://proxy.example:1080"], ["--proxy", "http://proxy.example"]):
            with self.subTest(argv=argv), mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit):
                    self._parse(["crawl", PLAYLIST_URL, "--yt", *argv])

    def test_invalid_proxy_in_config_exits(self):
        from doublefinger.cli import cmd_crawl
        with tempfile.TemporaryDirectory() as tmp:
            args = self._parse(["crawl", PLAYLIST_URL, "--yt"])
            cfg = {"output": {"base_dir": tmp}, "crawl": {"default_max_pages": 0},
                   "youtube": {"pause": 3.0, "proxy": "not a url"}}
            with mock.patch("doublefinger.cli.save_youtube") as save, mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as ctx:
                    cmd_crawl(args, cfg)
            self.assertEqual(ctx.exception.code, 1)
            save.assert_not_called()


class TestOutgoingIp(unittest.TestCase):
    def _lookup(self, *answers, proxy=None):
        """Look the IP up; each source gives an answer (bytes) or an error."""
        effects = []
        for answer in answers:
            if isinstance(answer, bytes):
                response = mock.MagicMock()
                response.__enter__.return_value.read.return_value = answer
                answer = response
            effects.append(answer)
        with mock.patch("doublefinger.youtube.urlopen", side_effect=effects) as direct, \
             mock.patch("doublefinger.youtube.build_opener") as build:
            build.return_value.open.side_effect = effects
            ip = real_outgoing_ip(proxy)
        return ip, direct, build.return_value.open

    def test_ip_as_google_sees_it(self):
        ip, direct, _ = self._lookup(b"192.0.2.1 => ams17s04 (192.0.2.0/27)\n")
        self.assertEqual(ip, "192.0.2.1")
        self.assertEqual(direct.call_count, 1)

    def test_second_source_when_the_first_fails(self):
        for first in (OSError("down"), b"<html>changed</html>", b"nonsense => x"):
            with self.subTest(first=first):
                self.assertEqual(self._lookup(first, b"fl=1\nip=2001:db8::1\nts=2\n")[0], "2001:db8::1")

    def test_unknown_when_every_source_fails(self):
        self.assertEqual(self._lookup(OSError(), OSError())[0], "unknown")

    def test_asked_through_the_proxy(self):
        ip, direct, proxied = self._lookup(b"192.0.2.9 => x", proxy="http://p.example:8080")
        self.assertEqual(ip, "192.0.2.9")
        direct.assert_not_called()
        proxied.assert_called_once()

    def test_printed_when_a_run_starts(self):
        from doublefinger.youtube import save_youtube
        with mock.patch("doublefinger.youtube.save_transcript"), mock.patch("builtins.print") as out:
            save_youtube(VIDEO_ID, Path("unused"))
        out.assert_any_call("Outgoing IP: 192.0.2.7")


class TestPauseAndProxy(unittest.TestCase):
    def test_pause_varies_within_half_of_the_average(self):
        from doublefinger.youtube import pause_duration
        values = [pause_duration(4.0) for _ in range(200)]
        self.assertTrue(all(2.0 <= v <= 6.0 for v in values))
        self.assertGreater(len(set(values)), 1)

    def test_zero_pause_stays_zero(self):
        from doublefinger.youtube import pause_duration
        self.assertEqual(pause_duration(0), 0.0)

    def test_proxy_description_hides_credentials(self):
        from doublefinger.youtube import describe_proxy
        self.assertEqual(describe_proxy("http://user:secret@proxy.example:3128"), "proxy.example:3128")

    def test_transcript_api_built_with_the_proxy(self):
        from doublefinger import youtube
        api_class = mock.MagicMock()
        config_class = mock.MagicMock()
        with mock.patch.object(youtube, "YouTubeTranscriptApi", api_class), \
             mock.patch.object(youtube, "RotatingProxyConfig", config_class):
            youtube._new_api("http://proxy.example:3128")
        config_class.assert_called_once_with(http_url="http://proxy.example:3128",
                                             https_url="http://proxy.example:3128")
        api_class.assert_called_once_with(proxy_config=config_class.return_value)

    def test_proxy_connections_are_not_kept_alive(self):
        from doublefinger import youtube
        if youtube.RotatingProxyConfig is None:
            self.skipTest("youtube-transcript-api not installed")
        config = youtube.RotatingProxyConfig(http_url="http://p.example:8080")
        self.assertTrue(config.prevent_keeping_connections_alive)
        self.assertEqual(config.to_requests_dict()["https"], "http://p.example:8080")

    def test_video_info_fetched_through_the_proxy(self):
        from doublefinger.youtube import fetch_video_info
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = json.dumps({"title": "T"}).encode()
        opener = mock.MagicMock()
        opener.open.return_value = response
        with mock.patch("doublefinger.youtube.build_opener", return_value=opener) as build, \
             mock.patch("doublefinger.youtube.urlopen") as direct:
            self.assertEqual(fetch_video_info(VIDEO_ID, proxy="http://proxy.example:3128"), {"title": "T"})
        build.assert_called_once()
        direct.assert_not_called()

    def test_playlist_listed_through_the_proxy(self):
        from doublefinger.youtube import list_playlist
        ydl = mock.MagicMock()
        ydl.__enter__.return_value = ydl
        ydl.extract_info.return_value = {"title": "L", "entries": []}
        yt_dlp = mock.MagicMock(YoutubeDL=mock.MagicMock(return_value=ydl))
        with mock.patch("doublefinger.youtube.yt_dlp", yt_dlp):
            list_playlist(PLAYLIST_ID, proxy="http://proxy.example:3128")
        self.assertEqual(yt_dlp.YoutubeDL.call_args.args[0]["proxy"], "http://proxy.example:3128")


PLAYLIST_ID = "PLabcDEF123"
PLAYLIST_URL = f"https://www.youtube.com/playlist?list={PLAYLIST_ID}"
OTHER_ID = "AbCdEfGhIjK"
THIRD_ID = "ZZZZZZZZZZZ"


class TestExtractPlaylistId(unittest.TestCase):
    def _extract(self, url):
        from doublefinger.youtube import extract_playlist_id
        return extract_playlist_id(url)

    def test_playlist_page(self):
        self.assertEqual(self._extract(PLAYLIST_URL), PLAYLIST_ID)

    def test_mobile_playlist_page(self):
        self.assertEqual(self._extract(f"https://m.youtube.com/playlist?list={PLAYLIST_ID}"), PLAYLIST_ID)

    def test_video_opened_from_playlist_is_a_video(self):
        self.assertIsNone(self._extract(f"https://www.youtube.com/watch?v={VIDEO_ID}&list={PLAYLIST_ID}"))

    def test_video_url_is_not_a_playlist(self):
        self.assertIsNone(self._extract(f"https://youtu.be/{VIDEO_ID}"))

    def test_other_host_is_rejected(self):
        self.assertIsNone(self._extract(f"https://example.com/playlist?list={PLAYLIST_ID}"))

    def test_playlist_page_without_list_is_rejected(self):
        self.assertIsNone(self._extract("https://www.youtube.com/playlist"))


class Gone(Exception):
    """Stands in for a permanent failure, such as TranscriptsDisabled."""

    cause = "Subtitles are disabled for this video"


def _api_for(*ids, missing=(), blocked=(), gone=()):
    """Stub API: one English track per video, except the given failures."""
    from doublefinger import youtube

    class Missing(youtube.CouldNotRetrieveTranscript):
        cause = "Subtitles are disabled for this video"

        def __init__(self):
            Exception.__init__(self)

    class Api:
        def __init__(self):
            self.calls = []

        def list(self, video_id):
            self.calls.append(video_id)
            if video_id in blocked:
                raise Blocked()
            if video_id in gone:
                raise Gone()
            if video_id in missing:
                raise Missing()
            return [_track("en", "English (auto-generated)", True, [_snippet(f"text of {video_id}", 0)])]

    return Api()


class Blocked(Exception):
    """Stands in for youtube_transcript_api.RequestBlocked."""


class TestSavePlaylist(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        for patcher in (
            mock.patch("doublefinger.youtube.fetch_video_info", return_value={"title": "A Talk"}),
            mock.patch("doublefinger.youtube._BLOCKING_ERRORS", (Blocked,)),
            mock.patch("doublefinger.youtube._PERMANENT_ERRORS", (Gone,)),
            mock.patch("builtins.print"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _save(self, ids, api, **kwargs):
        from doublefinger.youtube import save_playlist
        lister = lambda playlist_id: ("My list", list(ids))
        return save_playlist(PLAYLIST_URL, self.dir, api=api, lister=lister, pause=0, **kwargs)

    def test_one_note_per_video(self):
        api = _api_for()
        report = self._save([VIDEO_ID, OTHER_ID], api)
        self.assertEqual(report["saved"], [VIDEO_ID, OTHER_ID])
        for video_id in (VIDEO_ID, OTHER_ID):
            content = (self.dir / f"{video_id}.md").read_text(encoding="utf-8")
            self.assertIn(f"text of {video_id}", content)

    def test_video_already_saved_by_another_playlist_is_not_fetched(self):
        self._save([VIDEO_ID, OTHER_ID], _api_for())
        api = _api_for()
        report = self._save([OTHER_ID, THIRD_ID], api)
        self.assertEqual(api.calls, [THIRD_ID])
        self.assertEqual(report["skipped"], [OTHER_ID])
        self.assertEqual(report["saved"], [THIRD_ID])

    def test_note_present_without_manifest_entry_is_skipped(self):
        (self.dir / f"{VIDEO_ID}.md").write_text("my own note", encoding="utf-8")
        api = _api_for()
        self._save([VIDEO_ID], api)
        self.assertEqual(api.calls, [])
        self.assertEqual((self.dir / f"{VIDEO_ID}.md").read_text(encoding="utf-8"), "my own note")

    def test_video_listed_twice_is_fetched_once(self):
        api = _api_for()
        self._save([VIDEO_ID, VIDEO_ID, OTHER_ID], api)
        self.assertEqual(api.calls, [VIDEO_ID, OTHER_ID])

    def test_invalid_entries_are_ignored(self):
        api = _api_for()
        self._save([None, "short", VIDEO_ID], api)
        self.assertEqual(api.calls, [VIDEO_ID])

    def test_video_without_transcript_does_not_stop_the_run(self):
        report = self._save([VIDEO_ID, OTHER_ID], _api_for(missing={VIDEO_ID}))
        self.assertEqual(report["saved"], [OTHER_ID])
        self.assertEqual(report["failed"], [(VIDEO_ID, "Subtitles are disabled for this video")])
        self.assertFalse(report["stopped"])
        self.assertFalse((self.dir / f"{VIDEO_ID}.md").exists())

    def test_blocked_by_youtube_stops_the_run(self):
        api = _api_for(blocked={OTHER_ID})
        report = self._save([VIDEO_ID, OTHER_ID, THIRD_ID], api)
        self.assertTrue(report["stopped"])
        self.assertEqual(report["saved"], [VIDEO_ID])
        self.assertEqual(api.calls, [VIDEO_ID, OTHER_ID])

    def test_max_videos_counts_only_fetched_videos(self):
        self._save([VIDEO_ID], _api_for())
        api = _api_for()
        report = self._save([VIDEO_ID, OTHER_ID, THIRD_ID], api, max_videos=1)
        self.assertEqual(api.calls, [OTHER_ID])
        self.assertEqual(report["skipped"], [VIDEO_ID])

    def test_force_fetches_existing_notes_again(self):
        self._save([VIDEO_ID], _api_for())
        api = _api_for()
        self._save([VIDEO_ID], api, resume=False)
        self.assertEqual(api.calls, [VIDEO_ID])

    def test_every_video_recorded_in_manifest(self):
        from doublefinger.manifest import load_manifest
        self._save([VIDEO_ID, OTHER_ID], _api_for())
        pages = load_manifest(self.dir)["pages"]
        self.assertEqual(
            set(pages),
            {f"https://www.youtube.com/watch?v={VIDEO_ID}", f"https://www.youtube.com/watch?v={OTHER_ID}"},
        )

    def test_pause_between_fetches_only(self):
        from doublefinger.youtube import save_playlist
        with mock.patch("doublefinger.youtube.time.sleep") as sleep, \
             mock.patch("doublefinger.youtube.random.uniform", return_value=1.7) as uniform:
            save_playlist(PLAYLIST_URL, self.dir, api=_api_for(),
                          lister=lambda pid: ("L", [VIDEO_ID, OTHER_ID]), pause=2.0)
        uniform.assert_called_once_with(1.0, 3.0)
        sleep.assert_called_once_with(1.7)

    def test_default_lister_goes_through_the_proxy(self):
        from doublefinger.youtube import save_playlist
        with mock.patch("doublefinger.youtube.list_playlist", return_value=("L", [])) as lister:
            save_playlist(PLAYLIST_URL, self.dir, api=_api_for(), pause=0,
                          proxy="http://p.example:8080")
        lister.assert_called_once_with(PLAYLIST_ID, proxy="http://p.example:8080")

    def test_title_fetched_through_the_proxy(self):
        from doublefinger import youtube
        self._save([VIDEO_ID], _api_for(), proxy="http://p.example:8080")
        youtube.fetch_video_info.assert_called_with(VIDEO_ID, proxy="http://p.example:8080")

    def test_unreachable_proxy_stops_the_run_with_a_clear_message(self):
        from doublefinger import youtube

        class DeadProxy(Exception):
            pass

        api = mock.MagicMock()
        api.list.side_effect = DeadProxy()
        with mock.patch.object(youtube, "ProxyError", DeadProxy):
            with self.assertRaises(SystemExit) as ctx:
                self._save([VIDEO_ID, OTHER_ID], api)
        self.assertIn("Cannot reach the proxy", str(ctx.exception.code))
        self.assertEqual(api.list.call_count, 1)

    def test_network_error_does_not_stop_the_run(self):
        from doublefinger import youtube

        class Offline(Exception):
            pass

        good = _api_for()
        api = mock.MagicMock()
        api.list.side_effect = [Offline(), good.list(OTHER_ID)]
        with mock.patch.object(youtube, "RequestException", Offline):
            report = self._save([VIDEO_ID, OTHER_ID], api)
        self.assertEqual(report["saved"], [OTHER_ID])
        self.assertEqual(report["failed"][0][0], VIDEO_ID)
        self.assertIsNone(self._unavailable(VIDEO_ID))

    def _save_failing(self, failures, error="_BLOCKING_ERRORS", **kwargs):
        """Save two videos; the first ``failures`` requests are refused."""
        from doublefinger import youtube

        class Refused(Exception):
            pass

        good = _api_for()
        outcomes = iter([True] * failures)

        def answer(video_id):
            if next(outcomes, False):
                raise Refused()
            return good.list(video_id)

        api = mock.MagicMock()
        api.list.side_effect = answer
        value = (Refused,) if error == "_BLOCKING_ERRORS" else Refused
        with mock.patch.object(youtube, error, value):
            return self._save([VIDEO_ID, OTHER_ID], api, **kwargs), api

    def test_refused_video_tried_again_through_the_proxy(self):
        for error in ("_BLOCKING_ERRORS", "ProxyError", "RequestException"):
            with self.subTest(error=error):
                report, api = self._save_failing(2, error, proxy="http://p.example:8080", resume=False)
                self.assertEqual(report["saved"], [VIDEO_ID, OTHER_ID])
                self.assertEqual(api.list.call_count, 4)

    def test_proxy_blocked_on_every_attempt_stops_the_run(self):
        from doublefinger.youtube import PROXY_ATTEMPTS
        report, api = self._save_failing(99, proxy="http://p.example:8080")
        self.assertTrue(report["stopped"])
        self.assertEqual(api.list.call_count, PROXY_ATTEMPTS)
        printed = " ".join(str(c.args[0]) for c in print.call_args_list if c.args)
        self.assertIn("rotating residential", printed)

    def test_no_second_attempt_without_a_proxy(self):
        report, api = self._save_failing(1)
        self.assertTrue(report["stopped"])
        self.assertEqual(api.list.call_count, 1)

    def test_permanent_failure_not_tried_again_through_the_proxy(self):
        api = _api_for(gone={VIDEO_ID})
        self._save([VIDEO_ID], api, proxy="http://p.example:8080")
        self.assertEqual(api.calls, [VIDEO_ID])

    def test_blocked_message_suggests_pause_and_proxy(self):
        self._save([VIDEO_ID, OTHER_ID], _api_for(blocked=(VIDEO_ID,)))
        printed = " ".join(str(c.args[0]) for c in print.call_args_list if c.args)
        self.assertIn("192.0.2.7", printed)
        self.assertIn("--pause", printed)
        self.assertIn("--proxy", printed)

    def _unavailable(self, video_id):
        from doublefinger.manifest import load_manifest, unavailable_entry
        return unavailable_entry(load_manifest(self.dir), f"https://www.youtube.com/watch?v={video_id}")

    def test_permanent_failure_recorded_in_manifest(self):
        self._save([VIDEO_ID], _api_for(gone={VIDEO_ID}))
        self.assertEqual(self._unavailable(VIDEO_ID)["reason"], "Subtitles are disabled for this video")

    def test_recorded_video_not_asked_again(self):
        self._save([VIDEO_ID, OTHER_ID], _api_for(gone={VIDEO_ID}))
        api = _api_for()
        report = self._save([VIDEO_ID, OTHER_ID, THIRD_ID], api)
        self.assertEqual(api.calls, [THIRD_ID])
        self.assertEqual(report["known_unavailable"], [VIDEO_ID])
        self.assertEqual(report["failed"], [])

    def test_known_unavailable_does_not_count_against_max_videos(self):
        self._save([VIDEO_ID], _api_for(gone={VIDEO_ID}))
        api = _api_for()
        self._save([VIDEO_ID, OTHER_ID], api, max_videos=1)
        self.assertEqual(api.calls, [OTHER_ID])

    def test_force_retries_and_clears_the_record_on_success(self):
        self._save([VIDEO_ID], _api_for(gone={VIDEO_ID}))
        api = _api_for()
        report = self._save([VIDEO_ID], api, resume=False)
        self.assertEqual(api.calls, [VIDEO_ID])
        self.assertEqual(report["saved"], [VIDEO_ID])
        self.assertIsNone(self._unavailable(VIDEO_ID))

    def test_passing_failures_are_not_recorded(self):
        self._save([VIDEO_ID], _api_for(missing={VIDEO_ID}))
        self.assertIsNone(self._unavailable(VIDEO_ID))
        self._save([OTHER_ID], _api_for(blocked={OTHER_ID}))
        self.assertIsNone(self._unavailable(OTHER_ID))

    def test_single_video_run_tries_a_recorded_video_and_records_it(self):
        from doublefinger.youtube import save_transcript
        self._save([VIDEO_ID], _api_for(gone={VIDEO_ID}))
        api = _api_for()
        save_transcript(f"https://youtu.be/{VIDEO_ID}", self.dir, api=api)
        self.assertEqual(api.calls, [VIDEO_ID])
        self.assertIsNone(self._unavailable(VIDEO_ID))

    def test_single_video_failure_is_recorded_for_playlists(self):
        from doublefinger.youtube import save_transcript
        with self.assertRaises(SystemExit):
            save_transcript(f"https://youtu.be/{VIDEO_ID}", self.dir, api=_api_for(gone={VIDEO_ID}))
        api = _api_for()
        self._save([VIDEO_ID], api)
        self.assertEqual(api.calls, [])

    def test_video_url_is_rejected(self):
        from doublefinger.youtube import save_playlist
        with self.assertRaises(SystemExit):
            save_playlist(f"https://youtu.be/{VIDEO_ID}", self.dir, api=_api_for(), lister=lambda pid: ("L", []))


class TestListPlaylist(unittest.TestCase):
    def _ydl(self, info=None, error=None):
        ydl = mock.MagicMock()
        ydl.__enter__.return_value = ydl
        if error:
            ydl.extract_info.side_effect = error
        else:
            ydl.extract_info.return_value = info
        return mock.MagicMock(YoutubeDL=mock.MagicMock(return_value=ydl))

    def test_returns_title_and_ids_in_order(self):
        from doublefinger.youtube import list_playlist
        info = {"title": "My list", "entries": [{"id": VIDEO_ID}, {"id": OTHER_ID}]}
        with mock.patch("doublefinger.youtube.yt_dlp", self._ydl(info)):
            self.assertEqual(list_playlist(PLAYLIST_ID), ("My list", [VIDEO_ID, OTHER_ID]))

    def test_unreadable_playlist_exits(self):
        from doublefinger.youtube import list_playlist
        with mock.patch("doublefinger.youtube.yt_dlp", self._ydl(error=Exception("ERROR: The playlist does not exist."))):
            with self.assertRaises(SystemExit) as ctx:
                list_playlist(PLAYLIST_ID)
        self.assertIn("The playlist does not exist.", str(ctx.exception.code))

    def test_missing_yt_dlp_exits(self):
        from doublefinger.youtube import list_playlist
        with mock.patch("doublefinger.youtube.yt_dlp", None):
            with self.assertRaises(SystemExit):
                list_playlist(PLAYLIST_ID)


class TestSaveYoutube(unittest.TestCase):
    def test_playlist_url_goes_to_save_playlist(self):
        from doublefinger.youtube import save_youtube
        report = {"saved": [VIDEO_ID], "skipped": [], "failed": [], "stopped": False}
        with mock.patch("doublefinger.youtube.save_playlist", return_value=report) as playlist, \
             mock.patch("doublefinger.youtube.save_transcript") as single:
            self.assertTrue(save_youtube(PLAYLIST_URL, Path("/tmp"), max_videos=3))
        playlist.assert_called_once()
        self.assertEqual(playlist.call_args.kwargs["max_videos"], 3)
        self.assertIn("pause", playlist.call_args.kwargs)
        self.assertIsNone(playlist.call_args.kwargs["proxy"])
        single.assert_not_called()

    def test_failed_video_makes_the_playlist_incomplete(self):
        from doublefinger.youtube import save_youtube
        report = {"saved": [], "skipped": [], "failed": [(VIDEO_ID, "x")], "stopped": False}
        with mock.patch("doublefinger.youtube.save_playlist", return_value=report):
            self.assertFalse(save_youtube(PLAYLIST_URL, Path("/tmp")))

    def test_video_url_with_list_parameter_saves_one_video(self):
        from doublefinger.youtube import save_youtube
        with mock.patch("doublefinger.youtube.save_playlist") as playlist, \
             mock.patch("doublefinger.youtube.save_transcript") as single:
            save_youtube(f"https://www.youtube.com/watch?v={VIDEO_ID}&list={PLAYLIST_ID}", Path("/tmp"))
        single.assert_called_once()
        playlist.assert_not_called()


if __name__ == "__main__":
    unittest.main()
