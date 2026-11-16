"""The environment a start runs with: Strata's own for the model, your profile over it (official_env.py, the rows it
adds to the settings menu, and the main menu's lines for the drafter and those two settings).

Nothing here writes a profile, a run config of a profile or an engine file, and no engine is started: the files that
would be read are written into a temporary folder, and what cannot be written is said to the test instead."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# the temporary homes are named before any module of this checkout reads them: the real profile and state folders of
# this machine are never the ones these tests read
_HOME = tempfile.mkdtemp(prefix="strata-tui-env-test-")
os.environ.setdefault("STRATA_TUI_PROFILES", os.path.join(_HOME, "profiles"))
os.environ.setdefault("STRATA_TUI_STATE", os.path.join(_HOME, "state"))

import manager_config                                        # noqa: E402
ROOT = manager_config.strata_root()                            # the installed Strata: its setup.py and its tools
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import official_env as O                                     # noqa: E402
import profiles as P                                          # noqa: E402
import settings_spec as S                                     # noqa: E402

spec = importlib.util.spec_from_file_location("strata_tui_env_test", HERE / "STRATA-TUI.py")
assert spec is not None and spec.loader is not None
tui = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = tui
spec.loader.exec_module(tui)                                  # the TUI itself, for its menu lines and its start preview

DEFAULT = HERE / "profiles-default" / "qwen3.8-iq3s-dflash2.json"
Q8_0 = 8                                                       # the GGML type number the engine reads as Q8_0
F32 = 0


def profile(env: dict | None = None, pack: str = r"E:\Model\d\x.q4_0-selq4.pack") -> dict:
    """A profile of this TUI, from the shipped verified settings, with the files and the environment of a test."""
    prof = copy.deepcopy(P.load(DEFAULT))
    prof["model"] = {"pack": pack, "native": r"E:\Model\m\x-00001-of-00004.gguf",
                     "tokenizer": r"E:\Model\t\tokenizer.model"}
    prof["env"] = dict(env or {})
    return prof


def write_gguf(path: Path, tensors: dict, index: int = 0, count: int = 1) -> Path:
    """A GGUF header with tensor rows only (no weights): the reader stops at the tensor list, and so does the test.
    `tensors` is {name: (dimensions, type number)}; the type numbers are the engine's (8 is Q8_0)."""
    def text(value: str) -> bytes:
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    md = {"general.architecture": "qwen4exp", "split.no": index, "split.count": count}
    out = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(md))
    for key, value in md.items():
        out += text(key) + (struct.pack("<I", 8) + text(value) if isinstance(value, str)
                            else struct.pack("<II", 4, value))
    for name, (dims, kind) in tensors.items():
        out += text(name) + struct.pack("<I", len(dims))
        out += b"".join(struct.pack("<Q", d) for d in dims)
        out += struct.pack("<I", kind) + struct.pack("<Q", 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out + b"\0" * 32)
    return path


def root_folder(case: unittest.TestCase, config: dict | None = None, retired: tuple = (),
                live: tuple = ()) -> Path:
    """A Strata folder of a test: one run config of a model when asked for, and the engine's settings register with
    the names told as retired and the ones told as still read.  Everything lands in the case's own temporary folder."""
    root = Path(case.temp.name)
    (root / "data").mkdir(parents=True, exist_ok=True)
    if config is not None:
        (root / "strata-model.json").write_text(json.dumps(config), encoding="utf-8")
    entries = [{"name": n, "status": "retired", "since": "v0.2.12"} for n in retired]
    entries += [{"name": n, "status": "live"} for n in live]
    (root / "data" / "settings-register.json").write_text(json.dumps({"settings": entries}), encoding="utf-8")
    return root


class OfficialThenProfile(unittest.TestCase):
    """The order a start runs with: the official layer first, this profile's own values over it."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.prof = profile({"STRATA_ROUTE_TAIL_SKIP": "5", "STRATA_ROUTE_PRIOR": "1.5"})
        self.root = root_folder(self, {"model_name": "UD-Q4_K_XL", "args": ["--pack", self.prof["model"]["pack"]],
                                       "env": {"STRATA_HC_Q8": "1", "STRATA_MMQ_KQ": "0"}})

    def info(self, **kw) -> dict:
        return O.official_environment(self.prof, strata_root=self.root, family="unsloth", model="UD-Q4_K_XL",
                                      ram=1e9, gguf_q8_hc=True, **kw)

    def test_the_run_config_of_strata_is_found_by_the_pack_both_of_them_name(self):
        path, cfg = O.config_for(self.prof, self.root)
        self.assertEqual(path.name, "strata-model.json")
        self.assertEqual(cfg["env"]["STRATA_HC_Q8"], "1")

    def test_the_official_layer_is_the_file_and_the_rules_together(self):
        info = self.info()
        self.assertEqual(info["base"], {"STRATA_HC_Q8": "1", "STRATA_MMQ_KQ": "0"})
        self.assertEqual(info["rules"], {O.TAIL_SKIP: "0"})
        self.assertEqual(info["official"], {"STRATA_HC_Q8": "1", "STRATA_MMQ_KQ": "0", O.TAIL_SKIP: "0"})

    def test_the_profile_wins_key_for_key_over_the_official_layer(self):
        info = self.info()
        self.assertEqual(info["final"][O.TAIL_SKIP], "5")           # the profile's own rank, not setup's 0
        self.assertEqual(info["final"]["STRATA_MMQ_KQ"], "0")       # the official layer's value stands where the profile has none
        self.assertEqual(info["source"][O.TAIL_SKIP], "profile")
        self.assertEqual(info["source"]["STRATA_MMQ_KQ"], "official")

    def test_the_run_config_holds_the_merged_environment_and_the_profile_file_stays_as_it_is(self):
        info = self.info()
        before = copy.deepcopy(self.prof)
        with tempfile.TemporaryDirectory() as d:
            cfg = P.run_config(self.prof, strata_root=Path(d), components=Path(d), log_path=Path(d) / "e.log",
                               official_env=info["official"])
        self.assertEqual(cfg["env"][O.TAIL_SKIP], "5")
        self.assertEqual(cfg["env"][O.HC_Q8], "1")                  # nothing of it in the profile, and it still starts
        self.assertEqual(cfg["env"]["STRATA_ROUTE_PRIOR"], "1.5")
        self.assertEqual(self.prof["env"], before["env"])           # the profile file itself is never written here

    def test_a_profile_with_no_run_config_of_its_own_still_runs_with_its_own_values(self):
        with tempfile.TemporaryDirectory() as d:                 # a Strata folder that has no run config of this model
            info = O.official_environment(self.prof, strata_root=Path(d), family=None, model=None, gguf_q8_hc=True)
            self.assertIsNone(info["config"])
            self.assertEqual(info["official"], {})
            self.assertEqual(info["final"], self.prof["env"])
            self.assertIn("unknown", info["why"])

    def test_the_menu_shows_which_value_is_in_force_and_who_said_it(self):
        info = self.info()
        self.assertEqual(O.tail_skip_state(self.prof, info["official"])["shown"],
                         "on (rank 5) - profile (yours)")
        self.assertEqual(O.hc_q8_state(self.prof, info["official"], gguf_q8_hc=True)["shown"],
                         f"on - {O.SOURCES['official']}")            # nobody of it in the profile: the file's value stands
        self.assertEqual(O.hc_q8_state(profile({O.HC_Q8: "0"}), {}, gguf_q8_hc=True)["shown"],
                         f"off - {O.SOURCES['profile']}")


class SetupRules(unittest.TestCase):
    """setup.py:4465-4483 for the installed Strata, recomputed with the numbers of its own table."""

    def setUp(self):
        self.cfg = {"args": ["--native", "x.gguf"]}

    def rules(self, family="unsloth", model="UD-Q4_K_XL", **kw):
        return O.setup_rules(family, model, self.cfg, **kw)

    def test_outside_the_ram_budget_an_unsloth_file_gets_the_tail_skip_off(self):
        env, why = self.rules(ram=1e9)
        self.assertEqual(env, {O.TAIL_SKIP: "0"})
        self.assertIn("UD-Q4_K_XL", why)

    def test_inside_the_ram_budget_the_engine_keeps_its_own_rank(self):
        env, why = self.rules(ram=1.0)                                # one GiB of RAM: the experts do not fit beside it
        self.assertEqual(env, {})
        self.assertIn("RAM budget", why)

    def test_the_ram_of_this_computer_is_measured_and_not_written_down(self):
        self.assertIsInstance(O.live_ram_gib(), float)       # the live counter of this machine answers

    def test_q5_and_q6_k_xs_get_the_k_quant_prompt_kernels_too(self):
        self.assertEqual(self.rules(model="UD-Q6_K_XL", ram=1e9)[0],
                         {"STRATA_MMQ_KQ": "1", O.TAIL_SKIP: "0"})

    def test_a_non_unsloth_pack_gets_nothing_of_its_own(self):
        env, why = self.rules(family="qwen", model="IQ3_S", ram=1e9)
        self.assertEqual(env, {})
        self.assertIn("not an Unsloth file", why)

    def test_a_model_the_installed_setup_names_not_leaves_the_tail_skip_alone(self):
        env, why = self.rules(model="NOT-A-MODEL", ram=1e9)
        self.assertEqual(env, {})
        self.assertIn("cannot be told", why)

    def test_windows_needs_no_answer_about_the_gfx_of_the_card(self):
        self.assertEqual(self.rules(ram=1e9, hip=True, win=True)[0], {O.TAIL_SKIP: "0"})

    def test_an_amd_card_that_is_not_known_keeps_the_engines_own_rank(self):
        env, why = self.rules(ram=1e9, hip=True, win=False)
        self.assertEqual(env, {})
        self.assertIn("gfx of the card is not known", why)

    def test_the_gfx12_answer_of_setup_is_the_only_one_that_keeps_the_skip_on_linux(self):
        self.assertEqual(self.rules(ram=1e9, hip=True, win=False, arch="gfx1200")[0], {})
        self.assertEqual(self.rules(ram=1e9, hip=True, win=False, arch="gfx1100")[0], {O.TAIL_SKIP: "0"})

    def test_the_mode_of_the_official_config_is_the_mode_the_rules_are_asked_about(self):
        asked = {"args": ["--resident-budget-gib", "48"]}
        self.assertTrue(O.in_budget_mode(asked, "UD-Q4_K_XL", ram=1e9))   # asked for: the budget mode, and no 0 written
        self.assertEqual(O.setup_rules("unsloth", "UD-Q4_K_XL", asked, ram=1e9)[0], {})


class TheEngineOwnDefaultOfQ8Hc(unittest.TestCase):
    """STRATA_HC_Q8: nobody writes it any more; the engine turns it on for the files that ship their hc rows as Q8_0."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "model"

    def gguf(self, tensors, index=0, count=1):
        return write_gguf(self.folder / f"m-{index + 1:05d}-of-{count:05d}.gguf", tensors, index, count)

    def test_the_rows_the_engine_looks_for_are_the_down_rows_of_a_block(self):
        good = self.gguf({"blk.0.hc_attn_down.weight": ([4, 4], Q8_0), "blk.0.hc_ffn_down.weight": ([4, 4], Q8_0)})
        self.assertTrue(O.gguf_carries_q8_hc([good]))

    def test_a_file_without_those_rows_says_off_without_waiting_for_an_answer(self):
        self.assertFalse(O.gguf_carries_q8_hc([self.gguf({"blk.0.hc_attn_down.weight": ([4, 4], F32)})]))

    def test_the_inject_rows_are_not_the_ones_the_engine_reads(self):
        self.assertFalse(O.gguf_carries_q8_hc([self.gguf({"blk.0.hc_attn_inject.weight": ([4, 4], Q8_0)})]))

    def test_a_row_of_one_dimension_is_not_a_projection(self):
        self.assertFalse(O.gguf_carries_q8_hc([self.gguf({"blk.0.hc_attn_down.weight": ([4], Q8_0)})]))

    def test_nothing_could_be_read_is_an_answer_of_its_own(self):
        self.assertIsNone(O.gguf_carries_q8_hc([self.folder / "not-there.gguf"]))
        self.assertIn("no GGUF", O.hc_q8_state({}, {}, gguf_q8_hc=None)["shown"])

    def test_all_the_shards_are_read_because_the_first_holds_nothing_of_their_weights(self):
        for i in range(4):
            self.gguf({"blk.0.hc_attn_down.weight": ([4, 4], Q8_0)} if i else {}, i, 4)
        (self.folder / "m-00001-of-00004-extra.gguf").write_bytes(b"GGUF")   # a name of no shard
        prof = profile()
        prof["model"]["native"] = str(self.folder / "m-00001-of-00004.gguf")
        shards = [p.name for p in O.gguf_shards(prof)]
        self.assertEqual(shards, [f"m-{i:05d}-of-00004.gguf" for i in range(1, 5)])
        self.assertTrue(O.gguf_carries_q8_hc(O.gguf_shards(prof)))           # found in a later shard

    def test_the_menu_line_names_the_engine_default_and_its_reason(self):
        self.assertEqual(O.hc_q8_state({}, {}, gguf_q8_hc=True)["state"], "on")
        self.assertIn("engine's default", O.hc_q8_state({}, {}, gguf_q8_hc=True)["shown"])
        self.assertIn("no Q8_0 hyper-connection", O.hc_q8_state({}, {}, gguf_q8_hc=False)["shown"])


class ToldButNotRemoved(unittest.TestCase):
    """A variable the engine's register says is retired: told about, and left in the file where it is."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.prof = profile({"STRATA_TEST_RETIRED": "1", "STRATA_LIVE_SETTING": "1"})
        self.root = root_folder(self, retired=("STRATA_TEST_RETIRED",), live=("STRATA_LIVE_SETTING",))

    def info(self):
        return O.official_environment(self.prof, strata_root=self.root, gguf_q8_hc=False)

    def test_a_retired_variable_is_named_and_its_live_sibling_is_not(self):
        self.assertEqual(self.info()["retired"], {"STRATA_TEST_RETIRED": "v0.2.12"})

    def test_the_row_of_it_is_shown_only_and_names_the_version(self):
        rows = {i.key: i for i in S.env_items(self.info())}
        row = rows["retired:STRATA_TEST_RETIRED"]
        self.assertTrue(row.locked)
        self.assertIn("v0.2.12", row.desc)
        self.assertEqual(row.get(self.prof), "1 - your profile, and the engine ignores it")

    def test_the_profile_keeps_the_value_of_a_retired_variable_where_it_was(self):
        before = copy.deepcopy(self.prof)
        self.info()
        S.env_items(self.info())
        self.assertEqual(self.prof, before)


class ThreeWaySwitches(unittest.TestCase):
    """on, off, or follow official (which writes nothing at all in the profile)."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = root_folder(self)
        self.prof = profile({})

    def test_the_two_switches_are_read_from_the_environment_of_the_profile(self):
        switches = {i.key: i for i in S.env_items(self.info())}
        self.assertEqual(switches["tail_skip_official"].get(self.prof), S.ENV_FOLLOW)
        self.assertEqual(switches["hc_q8_official"].get(self.prof), S.ENV_FOLLOW)

    def test_a_value_is_written_by_its_own_side_and_the_rank_shows_the_rank_of_it(self):
        for key, var, on in (("tail_skip_official", O.TAIL_SKIP, "7"), ("hc_q8_official", O.HC_Q8, "1")):
            switch = next(i for i in S.env_items(self.info()) if i.key == key)
            self.assertEqual(S.apply(switch, self.prof, "on")["env"][var], on)
            self.assertEqual(S.apply(switch, self.prof, "off")["env"][var], "0")
            self.assertNotIn(var, S.apply(switch, self.prof, S.ENV_FOLLOW)["env"])

    def test_follow_official_writes_nothing_and_gives_the_value_back(self):
        with_value = profile({O.TAIL_SKIP: "4"})
        switch = next(i for i in S.env_items(self.info()) if i.key == "tail_skip_official")
        self.assertEqual(switch.get(with_value), "on (rank 4)")
        self.assertNotIn(O.TAIL_SKIP, S.apply(switch, with_value, S.ENV_FOLLOW)["env"])
        self.assertEqual(P.flag_value(self.prof["args"], "--max-context"),
                         P.flag_value(with_value["args"], "--max-context"))   # nothing else of a profile is touched

    def test_a_bad_value_is_refused_and_nothing_else_is_touched(self):
        switch = next(i for i in S.env_items(self.info()) if i.key == "hc_q8_official")
        with self.assertRaises(S.Invalid):
            S.apply(switch, self.prof, "sometimes")
        self.assertEqual(self.prof["env"], {})

    def info(self):
        return O.official_environment(self.prof, strata_root=self.root, gguf_q8_hc=False)


class RunningAndSelected(unittest.TestCase):
    """The drafter line: the running engine answers for itself, and the profile the cursor is on answers for itself."""

    TUNED = r"E:\Model\d\x.strata1.q4_0-selq4.pack"
    STOCK = r"E:\Model\d\other.q4_0-selq4.pack"

    def setUp(self):
        self.prof = profile({})
        S.set_flag(self.prof, "--draft-model", self.TUNED)

    def row(self, kind="profile", prof=None):
        return types.SimpleNamespace(kind=kind, profile=prof if prof is not None else self.prof)

    def test_a_pack_of_this_model_is_named_tuned_and_a_stock_one_is_named_stock(self):
        self.assertEqual(S.pack_name(self.prof, self.TUNED), "tuned (strata1)")
        self.assertEqual(S.pack_name(self.prof, self.STOCK), "stock (selq4)")
        self.assertIn("tuned (strata1)", tui.drafter_text(self.prof))

    def test_the_running_line_is_the_drafter_of_the_command_line_of_the_engine(self):
        answer = tui.drafter_of_start({"start": {"argv": ["--serve", "--draft-model", self.STOCK],
                                                 "drafter": "dflash2"}}, self.prof)
        self.assertEqual(answer["pack"], self.STOCK)
        self.assertIn("stock (selq4)", answer["shown"])

    def test_a_start_line_that_names_no_drafter_file_is_said_as_the_engine_says(self):
        self.assertIn("no drafter", tui.drafter_of_start({"start": {"argv": ["--serve"], "drafter": "off"}},
                                                         self.prof)["shown"])
        self.assertIn("no drafter", tui.drafter_of_start({"start": {"argv": ["--serve"], "drafter": None}},
                                                        self.prof)["shown"])

    def test_an_engine_log_that_holds_no_start_line_says_that_it_holds_none(self):
        self.assertIn("unknown", tui.drafter_of_start({"start": {"argv": None, "drafter": "unknown"}},
                                                      self.prof)["shown"])

    def test_the_menu_shows_the_running_engine_and_the_profile_apart(self):
        live = (8080, {}, "", [], {"shown": "dflash2 \u00b7 stock (selq4)", "pack": self.STOCK,
                                   "mode": "dflash2", "source": "engine log"})
        lines = tui.drafter_lines([self.row()], 0, live)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("Drafter (running):"), lines[0])
        self.assertIn("stock (selq4)", lines[0])                    # the running engine's own, which is not the profile's
        self.assertTrue(lines[1].startswith("Drafter (profile):"), lines[1])
        self.assertIn("tuned (strata1)", lines[1])

    def test_a_selected_profile_line_without_a_running_engine_is_only_the_selected_profile(self):
        lines = tui.drafter_lines([self.row()], 0, None)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("Drafter (profile):"))
        self.assertNotIn("running", " ".join(lines))

    def test_a_row_that_is_not_a_profile_shows_nothing_of_a_profile(self):
        self.assertEqual(tui.drafter_lines([self.row(kind="config")], 0, None), [])

    def test_the_running_line_without_an_answer_says_that_it_cannot_read_the_log(self):
        lines = tui.drafter_lines([self.row()], 0, (8080, {}, "", [], None))
        self.assertIn("could not read", lines[0])


class ShownRowsOfTheEnvironment(unittest.TestCase):
    """The rows of E that show a value of a start and nothing else: they are shown, and they cannot be changed."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.prof = profile({O.TAIL_SKIP: "4"})
        self.root = root_folder(self, {"model_name": "UD-Q4_K_XL", "args": ["--pack", self.prof["model"]["pack"]],
                                       "env": {"STRATA_HC_Q8": "1"}})
        self.info = O.official_environment(self.prof, strata_root=self.root, family="unsloth", model="UD-Q4_K_XL",
                                           ram=1e9, gguf_q8_hc=True)
        self.rows = {i.key: i for i in S.env_items(self.info)}

    def test_every_value_of_the_merged_environment_has_a_row_of_its_own(self):
        self.assertEqual(sorted(k for k in self.rows if k.startswith("env:")),
                         sorted("env:" + v for v in self.info["final"]))

    def test_a_value_of_the_profile_is_shown_as_the_profile_says(self):
        self.assertEqual(self.rows["env:" + O.TAIL_SKIP].get(self.prof), "4 - your profile")

    def test_a_value_of_the_official_layer_is_shown_as_strata_says(self):
        self.assertEqual(self.rows["env:" + O.HC_Q8].get(self.prof), "1 - Strata's own (official)")

    def test_a_shown_row_is_read_only(self):
        with self.assertRaises(S.Invalid):
            S.apply(self.rows["env:" + O.HC_Q8], self.prof, "0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
