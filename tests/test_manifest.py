import json
import tempfile
import unittest
from pathlib import Path


class TestManifestRoundTrip(unittest.TestCase):
    def test_missing_manifest_returns_empty(self):
        from doublefinger.manifest import load_manifest
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = load_manifest(Path(tmpdir))
            self.assertEqual(manifest["pages"], {})

    def test_recorded_page_survives_save_and_load(self):
        from doublefinger.manifest import load_manifest, record_page, save_manifest
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir)
            manifest = load_manifest(out)
            record_page(manifest, "https://example.com/docs", "docs.md",
                        "# Docs", ["https://example.com/docs/api"])
            save_manifest(out, manifest)

            reloaded = load_manifest(out)
            entry = reloaded["pages"]["https://example.com/docs"]
            self.assertEqual(entry["file"], "docs.md")
            self.assertEqual(entry["links"], ["https://example.com/docs/api"])
            self.assertIn("crawled_at", entry)

    def test_content_hash_matches_identical_content(self):
        from doublefinger.manifest import content_hash
        self.assertEqual(content_hash("# Docs"), content_hash("# Docs"))
        self.assertNotEqual(content_hash("# Docs"), content_hash("# Other"))

    def test_manifest_is_hidden_from_list_outputs(self):
        """The manifest must not be counted as a crawled page."""
        from doublefinger.manifest import new_manifest, save_manifest
        from doublefinger.outputs import list_outputs
        with tempfile.TemporaryDirectory() as base:
            crawl_dir = Path(base) / "com.example"
            crawl_dir.mkdir()
            (crawl_dir / "index.md").write_text("# Hello")
            save_manifest(crawl_dir, new_manifest())

            entry = list_outputs(Path(base))[0]
            self.assertEqual(entry["file_count"], 1)


class TestManifestResilience(unittest.TestCase):
    def test_corrupt_manifest_warns_and_returns_empty(self):
        from doublefinger.manifest import MANIFEST_NAME, load_manifest
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir)
            (out / MANIFEST_NAME).write_text("{not valid json")
            with self.assertWarns(UserWarning):
                manifest = load_manifest(out)
            self.assertEqual(manifest["pages"], {})

    def test_manifest_of_unexpected_shape_warns_and_returns_empty(self):
        from doublefinger.manifest import MANIFEST_NAME, load_manifest
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir)
            (out / MANIFEST_NAME).write_text(json.dumps(["not", "a", "dict"]))
            with self.assertWarns(UserWarning):
                manifest = load_manifest(out)
            self.assertEqual(manifest["pages"], {})


class TestIsRecorded(unittest.TestCase):
    def _recorded_dir(self, tmpdir, write_file=True):
        from doublefinger.manifest import record_page, new_manifest
        out = Path(tmpdir)
        manifest = new_manifest()
        record_page(manifest, "https://example.com/docs", "docs.md", "# Docs", [])
        if write_file:
            (out / "docs.md").write_text("# Docs")
        return out, manifest

    def test_recorded_page_with_file_present(self):
        from doublefinger.manifest import is_recorded
        with tempfile.TemporaryDirectory() as tmpdir:
            out, manifest = self._recorded_dir(tmpdir)
            self.assertTrue(is_recorded(manifest, "https://example.com/docs", out))

    def test_recorded_page_whose_file_was_deleted_is_not_recorded(self):
        """Deleting a .md file is enough to make the next crawl fetch it again."""
        from doublefinger.manifest import is_recorded
        with tempfile.TemporaryDirectory() as tmpdir:
            out, manifest = self._recorded_dir(tmpdir, write_file=False)
            self.assertFalse(is_recorded(manifest, "https://example.com/docs", out))

    def test_unknown_url_is_not_recorded(self):
        from doublefinger.manifest import is_recorded
        with tempfile.TemporaryDirectory() as tmpdir:
            out, manifest = self._recorded_dir(tmpdir)
            self.assertFalse(is_recorded(manifest, "https://example.com/other", out))

    def test_recorded_links_defaults_to_empty_for_legacy_entry(self):
        from doublefinger.manifest import recorded_links
        manifest = {"version": 1, "pages": {"https://example.com/": {"file": "index.md"}}}
        self.assertEqual(recorded_links(manifest, "https://example.com/"), [])



class TestUnavailable(unittest.TestCase):
    URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_record_and_read_back(self):
        from doublefinger.manifest import load_manifest, new_manifest, record_unavailable, save_manifest, unavailable_entry
        with tempfile.TemporaryDirectory() as tmp:
            manifest = new_manifest()
            record_unavailable(manifest, self.URL, "Subtitles are disabled for this video")
            save_manifest(Path(tmp), manifest)
            entry = unavailable_entry(load_manifest(Path(tmp)), self.URL)
        self.assertEqual(entry["reason"], "Subtitles are disabled for this video")
        self.assertIn("checked_at", entry)

    def test_unknown_url_has_no_entry(self):
        from doublefinger.manifest import new_manifest, unavailable_entry
        self.assertIsNone(unavailable_entry(new_manifest(), self.URL))

    def test_manifest_written_before_the_section_existed(self):
        import json
        from doublefinger.manifest import load_manifest, manifest_path
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path(Path(tmp)).write_text(json.dumps({"version": 1, "pages": {}}))
            self.assertEqual(load_manifest(Path(tmp))["unavailable"], {})

    def test_malformed_section_is_reset_pages_kept(self):
        import json
        from doublefinger.manifest import load_manifest, manifest_path
        pages = {self.URL: {"file": "x.md", "sha256": "0", "crawled_at": "", "links": []}}
        with tempfile.TemporaryDirectory() as tmp:
            manifest_path(Path(tmp)).write_text(json.dumps({"pages": pages, "unavailable": ["bad"]}))
            manifest = load_manifest(Path(tmp))
        self.assertEqual(manifest["unavailable"], {})
        self.assertEqual(manifest["pages"], pages)

    def test_saving_the_page_clears_the_record(self):
        from doublefinger.manifest import new_manifest, record_page, record_unavailable, unavailable_entry
        manifest = new_manifest()
        record_unavailable(manifest, self.URL, "Subtitles are disabled for this video")
        record_page(manifest, self.URL, "dQw4w9WgXcQ.md", "# Talk", [])
        self.assertIsNone(unavailable_entry(manifest, self.URL))

class TestTextHash(unittest.TestCase):
    def test_link_targets_are_ignored(self):
        from doublefinger.manifest import text_hash
        self.assertEqual(
            text_hash("[Skip](https://a.org/x#main)\n\n# T"),
            text_hash("[Skip](https://a.org/y_(z)#main)\n# T"),
        )

    def test_text_and_images_count(self):
        from doublefinger.manifest import text_hash
        self.assertNotEqual(text_hash("# A"), text_hash("# B"))
        self.assertNotEqual(text_hash("![](a.png)"), text_hash("![](b.png)"))

    def test_blank_text_has_no_hash(self):
        from doublefinger.manifest import text_hash
        self.assertIsNone(text_hash(" \n"))


if __name__ == "__main__":
    unittest.main()
