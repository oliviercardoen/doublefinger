import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class TestConfigDefaults(unittest.TestCase):
    def test_creates_config_with_defaults_if_missing(self):
        from doublefinger.config import load_config
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            cfg = load_config(config_path=config_path)
            self.assertTrue(config_path.exists())
            self.assertEqual(cfg["output"]["base_dir"], os.getcwd())
            self.assertEqual(cfg["crawl"]["default_max_pages"], 0)
            self.assertEqual(cfg["crawl"]["default_format"], "markdown")

    def test_reads_values_from_existing_file(self):
        from doublefinger.config import load_config
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text(
                '[output]\nbase_dir = "/tmp/mycrawls"\n\n[crawl]\ndefault_max_pages = 10\ndefault_format = "markdown"\n'
            )
            cfg = load_config(config_path=config_path)
            self.assertEqual(cfg["output"]["base_dir"], "/tmp/mycrawls")
            self.assertEqual(cfg["crawl"]["default_max_pages"], 10)

    def test_base_dir_tilde_is_expanded(self):
        from doublefinger.config import load_config
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text(
                '[output]\nbase_dir = "~/my-crawls"\n\n[crawl]\ndefault_max_pages = 0\ndefault_format = "markdown"\n'
            )
            cfg = load_config(config_path=config_path)
            self.assertFalse(cfg["output"]["base_dir"].startswith("~"))
            self.assertTrue(cfg["output"]["base_dir"].startswith("/"))

    def test_default_base_dir_follows_the_current_directory(self):
        from doublefinger.config import load_config
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir).resolve()
            # One file created with the defaults, one without base_dir.
            partial = root / "partial.toml"
            partial.write_text("[crawl]\ndefault_max_pages = 3\n")
            for config_path in (root / "config.toml", partial):
                for name in ("a", "b"):
                    workdir = root / name
                    workdir.mkdir(exist_ok=True)
                    os.chdir(workdir)
                    cfg = load_config(config_path=config_path)
                    self.assertEqual(cfg["output"]["base_dir"], str(workdir))
            os.chdir(previous)

    def test_example_file_matches_the_defaults(self):
        from doublefinger.config import DEFAULT_CONFIG, tomllib
        example = Path(__file__).resolve().parent.parent / "config.example.toml"
        self.assertEqual(tomllib.loads(example.read_text(encoding="utf-8")),
                         tomllib.loads(DEFAULT_CONFIG))

    def test_youtube_defaults_when_section_missing(self):
        from doublefinger.config import load_config
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text('[output]\nbase_dir = "."\n')
            cfg = load_config(config_path=config_path)
            self.assertEqual(cfg["youtube"], {"pause": 3.0, "proxy": ""})

    def test_youtube_values_read_from_file(self):
        from doublefinger.config import load_config
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text('[youtube]\npause = 8\nproxy = "http://proxy.example:3128"\n')
            cfg = load_config(config_path=config_path)
            self.assertEqual(cfg["youtube"]["pause"], 8.0)
            self.assertEqual(cfg["youtube"]["proxy"], "http://proxy.example:3128")

    def test_invalid_youtube_pause_raises(self):
        from doublefinger.config import load_config, ConfigError
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            for value in ("-1", '"slow"', "true"):
                config_path.write_text(f"[youtube]\npause = {value}\n")
                with self.subTest(value=value), self.assertRaises(ConfigError):
                    load_config(config_path=config_path)

    def test_overrides_keep_the_youtube_section(self):
        from doublefinger.config import apply_overrides
        cfg = {"output": {"base_dir": "/tmp"}, "crawl": {"default_max_pages": 0},
               "youtube": {"pause": 3.0, "proxy": ""}}
        self.assertEqual(apply_overrides(cfg, max_pages=2)["youtube"], {"pause": 3.0, "proxy": ""})

    def test_malformed_toml_raises_clear_error(self):
        from doublefinger.config import load_config, ConfigError
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = Path(tmpdir) / "config.toml"
            config_path.write_text("this is not valid toml ][[\n")
            with self.assertRaises(ConfigError) as ctx:
                load_config(config_path=config_path)
            self.assertIn(str(config_path), str(ctx.exception))

    def test_cli_flags_override_config_values(self):
        from doublefinger.config import apply_overrides
        cfg = {
            "output": {"base_dir": "/tmp/default"},
            "crawl": {"default_max_pages": 0, "default_format": "markdown"},
        }
        result = apply_overrides(cfg, output_dir="/tmp/override", max_pages=5)
        self.assertEqual(result["output"]["base_dir"], "/tmp/override")
        self.assertEqual(result["crawl"]["default_max_pages"], 5)


class TestCrawlOutputDirectory(unittest.TestCase):
    def _crawl_output_dir(self, workdir, *flags):
        """Run ``crawl`` from ``workdir`` with default settings, without network."""
        from doublefinger import cli
        from doublefinger.config import load_config
        captured = {}

        async def fake_crawl_site(**kwargs):
            captured.update(kwargs)

        previous = os.getcwd()
        os.chdir(workdir)
        try:
            cfg = load_config(config_path=workdir / "cfg" / "config.toml")
            argv = ["doublefinger", "crawl", "https://docs.crawl4ai.com/core/", *flags]
            with patch("sys.argv", argv), \
                    patch.object(cli, "load_config", return_value=cfg), \
                    patch.object(cli, "crawl_site", fake_crawl_site):
                cli.main()
            return captured["output_dir"].resolve()
        finally:
            os.chdir(previous)

    def test_without_flag_writes_under_the_current_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = Path(tmpdir).resolve()
            output_dir = self._crawl_output_dir(workdir)
            self.assertEqual(output_dir, workdir / "com.crawl4ai.docs.core")
            self.assertTrue(output_dir.is_dir())

    def test_short_and_long_flags_choose_the_directory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = Path(tmpdir).resolve()
            for flag in ("-o", "--output-dir"):
                self.assertEqual(self._crawl_output_dir(workdir, flag, "notes"), workdir / "notes")


class TestEntryPoint(unittest.TestCase):
    def _pyproject(self):
        try:
            import tomllib
        except ImportError:  # Python 3.10
            import tomli as tomllib
        root = Path(__file__).resolve().parent.parent
        with open(root / "pyproject.toml", "rb") as f:
            return tomllib.load(f)

    def test_console_script_points_at_a_callable(self):
        import importlib
        target = self._pyproject()["project"]["scripts"]["doublefinger"]
        module_name, _, attr = target.partition(":")
        self.assertTrue(callable(getattr(importlib.import_module(module_name), attr)))

    def test_python_dash_m_runs_the_same_main(self):
        from doublefinger import __main__, cli
        self.assertIs(__main__.main, cli.main)



class TestVersion(unittest.TestCase):
    def test_version_flag_prints_the_release(self):
        import contextlib
        import io
        from doublefinger import __version__
        from doublefinger.cli import build_parser
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as ctx:
            build_parser().parse_args(["--version"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertEqual(out.getvalue().strip(), f"doublefinger {__version__}")
        self.assertEqual(__version__, "0.6.1")

if __name__ == "__main__":
    unittest.main()
