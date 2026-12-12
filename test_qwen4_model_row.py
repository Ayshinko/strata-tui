"""Qwen4-35B-A3B GGUF build in its own folder (E:\\Model\\Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS, 2026-12-09): the folder that
an official q4_lite run config was made from is listed as a READY shape MODEL row.  Temp folders and tiny fake files
only: no header is read, no engine, network or process is touched."""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import manager_config
SOURCE = manager_config.source_dir(manager_config.strata_root())
sys.path.insert(0, str(SOURCE))
spec = importlib.util.spec_from_file_location('manager_q4_row_setup_test', SOURCE / 'setup.py')
official = importlib.util.module_from_spec(spec)
spec.loader.exec_module(official)
sys.modules.setdefault('setup', official)
spec = importlib.util.spec_from_file_location('manager_q4_row_tui_test', HERE / 'STRATA-TUI.py')
tui = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tui
spec.loader.exec_module(tui)

BUILD = "GSQ-RCO-IQ3_XXS"
SHARD1 = "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf"
SHARD2 = "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00002-of-00002.gguf"


class Qwen4GgufModelRow(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.models = self.tmp / "Model"
        self.folder = self.models / "Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS"
        for d in (".cache/huggingface", "mtp-patch", "tensor-allocation"):
            (self.folder / d).mkdir(parents=True)
        for name in (SHARD1, SHARD2, "mmproj-BF16.gguf", "mtp-patch/mtp-patch-20261207.bin"):
            (self.folder / name).write_bytes(b"x")
        self.install = self.tmp / "install"
        self.install.mkdir()
        prepared = self.models / "models" / "qwen4-35b-a3b" / "prepared" / BUILD
        self.base = self.install / "strata-qwen4-35b-a3b-gsq-rco-iq3_xxs.json"
        self.base.write_text(json.dumps({
            "exe": "component:strata-q4-lite", "arch": "qwen4exp_q4_lite",
            "model_name": "qwen4-35b-a3b-gsq-rco-iq3_xxs", "port": 8080,
            "args": ["--native", str(prepared / "trunk40-GSQ-RCO-IQ3_XXS.gguf"),
                     "--ple-gguf", str(self.folder / SHARD2), "--max-context", "131072"],
            "own_gguf_dir": str(self.folder)}))
        self.shape_rows = []

        def fake_shape_item(path, prof, problem=""):
            self.shape_rows.append((path, prof))
            return tui.Item(kind="shape", title=f"[profile] {prof['name']}", status="READY", path=path,
                            cfg={"args": ["--max-context", "131072"], "port": 8080}, profile_path=path, profile=prof)

        for name, value in [('strata_setup', official), ('STATE_DIR', self.tmp / 'state'),
                            ('shape_install_dirs', lambda: [self.install]), ('shape_item', fake_shape_item),
                            ('cached_header_check', self.no_header_read)]:
            p = patch.object(tui, name, value)
            p.start()
            self.addCleanup(p.stop)

    def no_header_read(self, folder, family, model):
        self.header_reads = getattr(self, "header_reads", 0) + 1
        return tui.HeaderCheck(False, model, None, None, None, 0, {}, "fake file: header not read")

    def scan(self):
        return tui.gguf_items(self.models, set())

    def test_identity_is_the_published_qwen4_build(self):
        self.assertEqual(tui.gguf_first_files(self.folder), [self.folder / SHARD1])
        self.assertEqual(tui.official_file_identity(self.folder / SHARD1), ("qwen4-35b-a3b", BUILD))

    def test_folder_with_official_config_is_a_ready_model_row(self):
        supported, unsupported = self.scan()
        rows = [x for x in supported if x.first_gguf == self.folder / SHARD1]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row.kind, row.status), ("shape_model", "READY"))
        self.assertEqual(row.title, "Qwen4-35B-A3B GSQ-RCO-IQ3_XXS  ·  128K")
        self.assertEqual(Path(row.profile["base"]), self.base)
        self.assertEqual(row.profile["shape"], "q4_lite")
        self.assertEqual(getattr(self, "header_reads", 0), 0)
        self.assertEqual([x for x in unsupported if x.path == self.folder], [])
        self.assertFalse((self.tmp / "state").exists())          # listing writes no draft profile

    def test_ready_user_profile_does_not_hide_the_model_row(self):
        covered = {("qwen4-35b-a3b", BUILD, None)}                # what all_items adds for a READY shape profile
        supported, _ = tui.gguf_items(self.models, covered)
        self.assertEqual([x.kind for x in supported if x.first_gguf == self.folder / SHARD1], ["shape_model"])

    def test_config_found_through_ple_folder_without_own_gguf_dir(self):
        cfg = json.loads(self.base.read_text())
        del cfg["own_gguf_dir"]
        self.base.write_text(json.dumps(cfg))
        supported, _ = self.scan()
        self.assertEqual([x.kind for x in supported if x.first_gguf == self.folder / SHARD1], ["shape_model"])

    def test_without_official_config_it_is_not_a_shape_row(self):
        self.base.unlink()
        supported, unsupported = self.scan()
        self.assertEqual([x for x in supported if x.kind == "shape_model"], [])
        self.assertEqual([x.first_gguf for x in unsupported], [self.folder / SHARD1])     # header check route, as before


if __name__ == "__main__":
    unittest.main()
