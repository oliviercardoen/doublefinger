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
            self.assertEqual(cfg["output"]["base_dir"], str(Path("~/Downloads").expanduser()))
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
        self.assertEqual(__version__, "0.4.0")

if __name__ == "__main__":
    unittest.main()
