"""The menu keeps the engine check and the gguf header check while the files they read are unchanged."""

import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from test_merged_load import tui


class FakeEngineComponent:
    def __init__(self, folder: Path, exe: Path):
        self.folder, self.exe, self.calls, self.fail = folder, exe, 0, None

    def engine_dir(self):
        return self.folder

    def expand(self, value, cfg=None, *, full=True):
        self.calls += 1
        if self.fail:
            raise RuntimeError(self.fail)
        return str(self.exe)


class EngineCheck(unittest.TestCase):
    def setUp(self):
        tui._ENGINE_CHECKS.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.exe = self.folder / "0.1.58" / "strata.exe"
        self.exe.parent.mkdir()
        self.exe.write_bytes(b"engine")
        self.fake = FakeEngineComponent(self.folder, self.exe)
        package = types.ModuleType("strata_control")
        package.engine_component = self.fake
        self.mods = patch.dict("sys.modules", {"strata_control": package, "strata_control.engine_component": self.fake})
        self.mods.start()

    def tearDown(self):
        self.mods.stop()
        self.tmp.cleanup()
        tui._ENGINE_CHECKS.clear()

    def check(self):
        return tui.engine_check("component:strata-engine", {})

    def test_unchanged_folder_is_checked_once(self):
        self.assertEqual(self.check(), (str(self.exe), None))
        self.assertEqual(self.check(), (str(self.exe), None))
        self.assertEqual(self.fake.calls, 1)

    def test_a_changed_engine_is_checked_again(self):
        self.check()
        self.exe.write_bytes(b"engine, replaced")
        self.check()
        self.assertEqual(self.fake.calls, 2)

    def test_a_new_version_is_checked_again(self):
        self.check()
        (self.folder / "0.1.59").mkdir()
        (self.folder / "0.1.59" / "strata.exe").write_bytes(b"new")
        self.check()
        self.assertEqual(self.fake.calls, 2)

    def test_a_same_size_rewrite_is_checked_again(self):
        self.check()
        st = self.exe.stat()
        os.utime(self.exe, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
        self.check()
        self.assertEqual(self.fake.calls, 2)

    def test_a_problem_is_reported_and_kept_until_the_folder_changes(self):
        self.fake.fail = "strata.exe does not match its recorded SHA-256"
        self.assertEqual(self.check(), (None, "strata.exe does not match its recorded SHA-256"))
        self.check()
        self.assertEqual(self.fake.calls, 1)
        self.fake.fail = None
        self.exe.write_bytes(b"engine, repaired")
        self.assertEqual(self.check(), (str(self.exe), None))

    def test_config_ready_reports_the_problem(self):
        self.fake.fail = "the component folder holds no engine package"
        ok, problems = tui.config_ready({"exe": "component:strata-engine", "args": []})
        self.assertFalse(ok)
        self.assertIn("Official engine component check: the component folder holds no engine package", problems)


class HeaderCheckCache(unittest.TestCase):
    def setUp(self):
        tui._HEADER_CHECKS.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.shard = self.folder / "m-00001-of-00002.gguf"
        self.shard.write_bytes(b"GGUF")
        self.calls = 0

    def tearDown(self):
        self.tmp.cleanup()
        tui._HEADER_CHECKS.clear()

    def fake_validate(self, folder, family, model):
        self.calls += 1
        return tui.HeaderCheck(True, model, "qwen4exp", 512, 10, 1, {}, "")

    def check(self, model="IQ3_S"):
        with patch.object(tui, "validate_gguf_headers", self.fake_validate):
            return tui.cached_header_check(self.folder, "qwen", model)

    def test_unchanged_files_are_read_once(self):
        self.check()
        self.assertTrue(self.check().ok)
        self.assertEqual(self.calls, 1)

    def test_a_changed_or_added_shard_is_read_again(self):
        self.check()
        self.shard.write_bytes(b"GGUF, longer")
        self.check()
        (self.folder / "m-00002-of-00002.gguf").write_bytes(b"GGUF")
        self.check()
        self.assertEqual(self.calls, 3)

    def test_another_model_name_is_its_own_check(self):
        self.check("IQ3_S")
        self.check("Q4_0")
        self.assertEqual(self.calls, 2)


if __name__ == "__main__":
    unittest.main()
