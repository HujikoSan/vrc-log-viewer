from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT_DIR / "src"))

from vrc_log_viewer import config


class SelfUserIdTests(unittest.TestCase):
    def test_returns_empty_string_when_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            missing_path = Path(temp_dir) / "missing.txt"
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(config, "ME_CONFIG_PATH", missing_path),
            ):
                self.assertEqual("", config.read_self_user_id())

    def test_environment_value_takes_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "me.txt"
            config_path.write_text("apiId: usr_example_config\n", encoding="utf-8")
            with (
                patch.dict(
                    os.environ,
                    {config.SELF_USER_ID_ENV: "usr_example_environment"},
                    clear=True,
                ),
                patch.object(config, "ME_CONFIG_PATH", config_path),
            ):
                self.assertEqual("usr_example_environment", config.read_self_user_id())

    def test_reads_example_config_when_environment_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            config_path = Path(temp_dir) / "me.txt"
            config_path.write_text("apiId: usr_example_config\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {}, clear=True),
                patch.object(config, "ME_CONFIG_PATH", config_path),
            ):
                self.assertEqual("usr_example_config", config.read_self_user_id())


if __name__ == "__main__":
    unittest.main()
