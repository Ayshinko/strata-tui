"""Server options in a profile ("server"): reasoning_close_retry goes into the run config, not into the engine command."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

_TMP = tempfile.mkdtemp(prefix="strata-tui-test-")          # never the real profiles / verified folders
os.environ["STRATA_TUI_PROFILES"] = os.path.join(_TMP, "profiles")
os.environ["STRATA_TUI_STATE"] = os.path.join(_TMP, "state")

import profiles as P  # noqa: E402
import settings_spec as S  # noqa: E402


def item():
    return next(i for i in S.ITEMS if i.key == "reasoning_close_retry")


def run_config(prof):
    with tempfile.TemporaryDirectory() as d:
        return P.run_config(prof, strata_root=Path(d), components=Path(d), log_path=Path(d) / "e.log")


class ReasoningCloseRetry(unittest.TestCase):
    def test_off_by_default_like_strata(self):
        v = S.verified()
        self.assertEqual(item().get(v), "off")
        self.assertNotIn("reasoning_close_retry", run_config(v))
        self.assertEqual(S.changed_items(v, v), [])

    def test_on_writes_the_run_config_key_and_leaves_the_engine_command(self):
        v = S.verified()
        on = S.apply(item(), v, "on")
        self.assertEqual(on["server"], {"reasoning_close_retry": True})
        cfg = run_config(on)
        self.assertIs(cfg["reasoning_close_retry"], True)
        self.assertEqual(cfg["args"], run_config(v)["args"])
        self.assertEqual(cfg["env"], run_config(v)["env"])
        self.assertEqual(S.changed_items(on, v), ["reasoning_close_retry"])

    def test_off_and_restore_remove_it(self):
        v = S.verified()
        on = S.apply(item(), v, "on")
        self.assertNotIn("server", S.apply(item(), on, "off"))
        back = S.restore(item(), on, v)
        self.assertEqual(item().get(back), "off")
        self.assertNotIn("reasoning_close_retry", run_config(back))

    def test_bad_input_is_refused(self):
        with self.assertRaises(S.Invalid):
            S.apply(item(), S.verified(), "maybe")

    def test_profile_file_is_checked(self):
        v = S.verified()
        for bad in ({"reasoning_close_retry": "yes"}, {"something_else": True}, ["reasoning_close_retry"]):
            p = dict(v, server=bad)
            with self.assertRaises(P.ProfileError):
                P.validate(p)
        P.validate(dict(v, server={"reasoning_close_retry": False}))
        self.assertNotIn("reasoning_close_retry", run_config(dict(v, server={"reasoning_close_retry": False})))

    def test_saved_and_loaded_unchanged(self):
        on = S.apply(item(), S.verified(), "on")
        path = Path(_TMP) / "profiles" / "close-retry.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        P.save(path, on)
        self.assertEqual(P.load(path)["server"], {"reasoning_close_retry": True})

    def test_strata_reads_the_same_key(self):
        server_py = Path(r"C:\AI\Runtime\Strata\serve\server.py")      # the installed Strata the TUI starts
        if not server_py.is_file():
            self.skipTest("no Strata checkout here")
        self.assertIn('cfg.get("reasoning_close_retry") is True', server_py.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
