"""Focused, no-engine tests for the merged LOAD MODEL workflow."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def load_tui():
    sys.modules.setdefault("setup", types.SimpleNamespace(MODELS={}, FAMILIES={}))
    sys.modules.setdefault("gguf_reader", types.SimpleNamespace(GGUFFile=object))
    path = Path(__file__).with_name("STRATA-TUI.py")
    spec = importlib.util.spec_from_file_location("strata_tui_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tui = load_tui()


def sample_item(path=None):
    path = path or Path("strata-test.json")
    cfg = {
        "model_name": "test", "log": "engine.log", "port": 8080,
        "args": ["--max-context", "65536", "--kv", "int8",
                 "--expert-cache", "auto"],
    }
    return tui.Item("config", "Qwen Test Q2_0", "READY", path, cfg=cfg,
                    family="qwen", model="Q2_0")


class MergedScreen(unittest.TestCase):
    pass

    pass

    pass

    pass

    pass

    pass

    pass


class FakeProc:
    def __init__(self, rc=0):
        self.returncode = rc
    def poll(self):
        return self.returncode


class OrderedRunner(unittest.TestCase):
    def test_commands_finish_in_order_before_serve(self):
        calls = []
        item = sample_item()
        with patch.object(tui, "_spawn_setup",
                          side_effect=lambda cmd, label: calls.append(cmd) or FakeProc()), \
             patch.object(tui, "start_item", side_effect=lambda unused: calls.append("serve") or False):
            runner = tui.LoadRunner(item, [["model-settings"], ["vram-settings"]])
            self.assertFalse(runner.alive()); self.assertIsNone(runner.finish())
            self.assertFalse(runner.alive()); self.assertIsNone(runner.finish())
            self.assertFalse(runner.alive())
        self.assertEqual(calls, [["model-settings"], ["vram-settings"], "serve"])

    def test_failed_command_prevents_serve(self):
        item = sample_item()
        with patch.object(tui, "_spawn_setup", return_value=FakeProc(7)), \
             patch.object(tui, "start_item") as start:
            runner = tui.LoadRunner(item, [["bad"]])
            self.assertFalse(runner.alive())
            self.assertEqual(runner.finish()[0], "ERROR")
        start.assert_not_called()


class SurgicalPersistence(unittest.TestCase):
    def test_vram_only_update_preserves_vision_kv_and_expert_cache(self):
        import manager_identity
        with tempfile.TemporaryDirectory() as td:
            config = Path(td) / "strata-test.json"
            original = {
                "vision": {"gpu": True, "max_tokens": 1024},
                "args": ["--max-context", "65536", "--kv", "int8",
                         "--expert-cache", "auto", "--vision"],
            }
            config.write_text(json.dumps(original), encoding="utf-8")
            args = types.SimpleNamespace(
                root=td, config=config.name, context=0, vision="",
                kv_resident=32768, vram_reserve_mib=512)
            self.assertEqual(manager_identity.apply_settings(args), 0)
            saved = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(saved["vision"], original["vision"])
            self.assertEqual(tui.arg_value(saved["args"], "--kv"), "int8")
            self.assertEqual(tui.arg_value(saved["args"], "--expert-cache"), "auto")
            self.assertEqual(tui.arg_value(saved["args"], "--kv-resident"), "32768")
            self.assertEqual(tui.arg_value(saved["args"], "--vram-reserve-mib"), "512")
            self.assertNotIn("--kv-ram", saved["args"])


if __name__ == "__main__":
    unittest.main()
