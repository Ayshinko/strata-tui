"""live_status with a Qwen4 server started outside the TUI (strata launch / the official start script), and the runtime
file check: the texts are the real ones of 2026-12-04 (compact-128k.engine.log, GET /metrics, the TUI's runtime file)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import live_status as L

Q4_LOG = r"""[strata] 2026-12-04 22:17:55 engine started: E:\strata\components\shapes\q4_lite\engine\0.1.74-windows-x86_64-cuda-cuda13\strata-q4-lite.exe --serve --model E:\Model\models\qwen4-35b-a3b\Qwen4-35B-A3B-Compact.strata --ple-gguf E:\Model\models\qwen4-35b-a3b\Qwen4-35B-A3B-PLE-Q8_0.gguf --max-ctx 131072 --kv int8 --mtp E:\Model\models\qwen4-35b-a3b\Qwen4-35B-A3B-MTP.strata --spec 2 --vram-reserve 1536
model Qwen4-35B-A3B-Compact tier compact format strata_v1.2 geometry q4_lite, 894 trunk tensors
PLE table Q8_0: 160003086 rows
q4lite: trunk 2.11 GiB, experts 8.00 GiB, 40 layers, load 0.5 s, packed S8 copies 0.00 GiB, embed_tokens on the host
MTP: weights 203 MiB (fp32), experts 254 MiB, scratch + KV 309 MiB, load 0.2 s
q4lite elastic: KV grows to 8195 cells (20 chunks taken from the experts)
"""

Q4_METRICS = {
    "engine": {"model": "Qwen4-35B-A3B-Compact.strata", "max_context": 131072, "version": "strata-q4-lite-serve-0",
               "engine": "strata-q4-lite-serve-0", "arch": "qwen4exp_q4_lite", "backend": "cuda", "tier": "B",
               "spec": "mtp", "loop": 0, "drafting": "mtp", "drafting_note": ""},
    "live": {"state": "idle", "tok_s": None},
    "requests": [{"decode_tok_s": 100.6, "projection": None}],
    "totals": {"output_tokens": 891, "decode_ms": 10000.0},
}

STALE_RUNTIME = {
    "pid": 2388, "process_token": "w:134408387077417178",
    "process_cmd": ["E:\\strata\\terminal\\current\\python\\python.exe", "E:\\strata\\terminal\\0.1.66\\serve\\server.py",
                    "--engine", "strata", "--config", "C:\\AI\\State\\strata-tui\\state\\run\\iq3_s.json", "--port", "8080"],
    "port": 8080, "config": "C:\\AI\\State\\strata-tui\\state\\run\\iq3_s.json", "model_name": "qwen3.8-flash-next-iq3_s",
    "profile": "C:\\AI\\State\\strata-tui\\profiles\\iq3_s.json",
    "engine_log": "C:\\AI\\State\\strata-tui\\state\\logs\\iq3_s.engine.log"}
Q4_HEALTH = {"status": "ok", "model": "qwen4-35b-a3b-compact", "family": "qwen4", "service": "strata"}


class ParseQ4Start(unittest.TestCase):
    def test_version_from_engine_folder_and_mtp_line(self):
        s = L.parse_start(L.last_start(Q4_LOG))
        self.assertEqual(s["version"], "0.1.74")
        self.assertEqual(s["drafter"], "mtp")
        self.assertIn("--mtp", s["argv"])
        self.assertIsNone(s["cvec"])

    def test_flash_next_session_line_still_wins(self):
        log = ("[strata] x engine started: E:\\strata\\components\\engine\\0.1.70-windows-x86_64-cuda-cuda13\\strata.exe "
               "--serve --pack P --draft dflash2 --draft-model D\nstrata generate: session is up (engine 0.1.73)\n"
               "strata serve: DFlash2 drafter on (D)\n")
        s = L.parse_start(L.last_start(log))
        self.assertEqual((s["version"], s["drafter"]), ("0.1.73", "dflash2"))


class StatusLine(unittest.TestCase):
    def snap(self, metrics, profile=None):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "compact-128k.engine.log"
            log.write_text(Q4_LOG, encoding="utf-8")
            with mock.patch.object(L, "fetch_json", return_value=metrics):
                return L.snapshot(8080, log, profile, None)

    def test_q4_line_names_engine_and_mtp_without_refusal_or_profile(self):
        line = L.status_line(self.snap(Q4_METRICS))
        self.assertIn("engine 0.1.74", line)
        self.assertIn("MTP", line)
        self.assertNotIn("refusal-vector", line)
        self.assertNotIn("args = profile", line)
        self.assertIn("last 100.6 tok/s", line)

    def test_metrics_drafting_wins_over_the_log(self):
        m = {**Q4_METRICS, "engine": {**Q4_METRICS["engine"], "drafting": "off"}}
        self.assertEqual(self.snap(m)["start"]["drafter"], "off")
        m = {**Q4_METRICS, "engine": {**Q4_METRICS["engine"], "drafting": "something-new"}}
        self.assertEqual(self.snap(m)["start"]["drafter"], "mtp")          # an unknown word: the log's answer stays

    def test_flash_next_line_keeps_refusal_text(self):
        snap = {"start": {"version": "0.1.70", "drafter": "dflash2"}, "metrics": {"last_tok_s": 90.0, "arch": "qwen4exp"},
                "diffs": [], "compared": True}
        line = L.status_line(snap)
        self.assertIn("refusal-vector off", line)
        self.assertIn("args = profile", line)


class OwnedRuntime(unittest.TestCase):
    def test_stale_file_of_another_model_is_not_believed(self):
        self.assertFalse(L.owned_runtime(STALE_RUNTIME, 8080, Q4_HEALTH))
        self.assertFalse(L.owned_runtime(STALE_RUNTIME, 8080, Q4_HEALTH, lambda *a: True))

    def test_same_model_needs_the_same_process(self):
        h = {"model": "qwen3.8-flash-next-iq3_s"}
        self.assertTrue(L.owned_runtime(STALE_RUNTIME, 8080, h, lambda pid, token, cmd: pid == 2388))
        self.assertFalse(L.owned_runtime(STALE_RUNTIME, 8080, h, lambda *a: False))       # pid gone or reused
        self.assertTrue(L.owned_runtime(STALE_RUNTIME, 8080, h))                           # no process check available

    def test_port_token_and_errors(self):
        h = {"model": "qwen3.8-flash-next-iq3_s"}
        self.assertFalse(L.owned_runtime(STALE_RUNTIME, 8081, h, lambda *a: True))
        self.assertFalse(L.owned_runtime({**STALE_RUNTIME, "process_token": None}, 8080, h, lambda *a: True))
        self.assertFalse(L.owned_runtime(STALE_RUNTIME, 8080, h, lambda *a: 1 / 0))
        self.assertFalse(L.owned_runtime(None, 8080, h))
        self.assertFalse(L.owned_runtime({"port": "x"}, 8080, h))


if __name__ == "__main__":
    unittest.main()
