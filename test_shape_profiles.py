"""Shape-engine profiles (Hy4-Flash, Inkling-2-Mini): seeding, values, run config, control folder, and that the Qwen
profile reader skips them."""
import json
import tempfile
import unittest
from pathlib import Path

import profiles
import shape_profiles as S


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class ShapeProfiles(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        comp = self.tmp / "components" / "control"
        for ver in ("0.1.64", "0.1.65"):
            write(comp / ver / "serve" / "server.py", {})
            write(comp / ver / "python" / "python.exe", {})
            write(comp / ver / "python" / "bin" / "python3", {})
        write(comp / "active.json", {"version": "0.1.65", "folder": "0.1.65"})
        self.model = write(self.tmp / "m" / "Inkling-2-Mini-SQ-20.strata", {})
        self.vision = write(self.tmp / "m" / "Inkling-2-Mini-Vision.strata", {})
        (self.tmp / "tok").mkdir()
        args = ["--native", str(self.model), "--max-context", "32768", "--vision", str(self.vision),
                "--vram-experts-gb", "7.11", "--ram-experts-gb", "8.57"]
        self.install = self.tmp / "install"
        self.base = write(self.install / "strata-inkling-2-mini-sq-20.json", {
            "exe": "component:strata-inkling", "args": args, "args_written": list(args),
            "cwd": str(comp / "0.1.64"), "tokenizer": str(self.tmp / "tok"),
            "model_name": "inkling-2-mini-sq-20", "arch": "inkling2_loop", "port": 8080,
            "drafting": "dspark", "parallel": 1})
        write(self.install / "strata-iq3_s.json", {"exe": "component:strata-engine", "args": []})
        self.profiles = self.tmp / "profiles"
        self.state = self.tmp / "state"
        write(self.profiles / "iq3_s.json", {"schema": "strata-tui.profile/1"})

    def test_find_and_seed_once(self):
        bases = S.find_bases([self.install])
        self.assertEqual([p.name for p in bases], ["strata-inkling-2-mini-sq-20.json"])
        made = S.seed(self.profiles, self.state, bases)
        self.assertEqual([p.name for p in made], ["inkling-2-mini-sq-20.json"])
        prof = S.load(made[0])
        self.assertEqual(prof["name"], "Inkling-2-Mini SQ-20")
        self.assertEqual(prof["shape"], "inkling2")
        made[0].unlink()                                  # deleted by the person: not made again
        self.assertEqual(S.seed(self.profiles, self.state, bases), [])

    def test_qwen_reader_skips_shape_profiles(self):
        S.seed(self.profiles, self.state, S.find_bases([self.install]))
        names = [p.name for p, _, _ in profiles.list_profiles(self.profiles)]
        self.assertNotIn("inkling-2-mini-sq-20.json", names)
        self.assertEqual([p.name for p, _, _ in S.list_profiles(self.profiles)], ["inkling-2-mini-sq-20.json"])

    def test_run_config_applies_values_and_active_control(self):
        cfg = json.loads(self.base.read_text())
        prof = S.new_profile(self.base, cfg)
        prof["values"] = {"context": "65536", "drafting": "off", "parallel": "2", "port": "8081",
                          "vram_experts": "7.5", "ep_split": "0.5"}
        S.validate(prof)
        control = S.control_dir(cfg)
        self.assertEqual(control.name, "0.1.65")           # the active one, not the stale cwd
        run = S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=control)
        self.assertEqual(S.arg_value(run["args"], "--max-context"), "65536")
        self.assertEqual(S.arg_value(run["args"], "--vram-experts-gb"), "7.5")
        self.assertEqual(S.arg_value(run["args"], "--ram-experts-gb"), "8.57")
        self.assertEqual(run["args"], run["args_written"])
        self.assertEqual((run["drafting"], run["parallel"], run["port"]), ("off", 2, 8081))
        self.assertEqual(run["env"], {"IK2_EP_SPLIT": "0.5"})
        self.assertEqual(run["cwd"], str(control))
        self.assertEqual(json.loads(self.base.read_text())["args"][3], "32768")   # official config untouched
        cmd = S.launch_command(control, self.tmp / "run.json", 8081)
        self.assertTrue(cmd[1].endswith("server.py"))
        self.assertEqual(cmd[-2:], ["--port", "8081"])
        self.assertEqual(S.missing(prof), [])

    def test_effective_and_validation(self):
        cfg = json.loads(self.base.read_text())
        prof = S.new_profile(self.base, cfg)
        eff = S.effective(prof, cfg)
        self.assertEqual(eff["context"], ("32768", "official"))
        self.assertEqual(eff["drafting"], ("dspark", "official"))
        self.assertEqual(eff["ep_split"], (None, "official"))
        for bad in ({"context": "1234"}, {"port": "x"}, {"nope": "1"}, {"drafting": "dfly2"}):
            p = dict(prof, values=bad)
            with self.assertRaises(S.ShapeProfileError):
                S.validate(p)

    def test_missing_files(self):
        prof = S.new_profile(self.base, json.loads(self.base.read_text()))
        self.model.unlink()
        self.assertTrue(any("--native" in m for m in S.missing(prof)))

    def _gguf_base(self):
        """An official GGUF config like sq-10-32k.json: "--draft off" in args, no --dspark."""
        cfg = json.loads(self.base.read_text())
        for key in ("args", "args_written"):
            cfg[key] = cfg[key] + ["--draft", "off"]
        cfg["drafting"] = "off"
        return cfg

    def test_dspark_on_drops_draft_off_and_adds_default_file(self):
        cfg = self._gguf_base()
        prof = S.new_profile(self.base, cfg)
        self.assertEqual(S.effective(prof, cfg)["dspark"], (None, "official"))   # untouched: nothing added
        self.assertEqual(S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)["args"], cfg["args"])
        prof["values"] = {"drafting": "dspark"}
        S.validate(prof)
        self.assertEqual(S.effective(prof, cfg)["dspark"], (S.DSPARK_DEFAULT, "default"))
        run = S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)
        self.assertNotIn("--draft", run["args"])           # the control server adds --draft dspark (+ window options)
        self.assertEqual(S.arg_value(run["args"], "--dspark"), S.DSPARK_DEFAULT)
        self.assertEqual(run["args"], run["args_written"])
        self.assertEqual(run["drafting"], "dspark")
        self.assertEqual(S.DSPARK_DEFAULT, r"E:\Model\Inkling-2-Mini-GGUF\dspark-Inkling-2-Mini-Q8_0.gguf")

    def test_dspark_own_file_and_missing(self):
        cfg = self._gguf_base()
        prof = S.new_profile(self.base, cfg)
        mine = self.tmp / "m" / "my-dspark.gguf"
        prof["values"] = {"drafting": "dspark", "dspark": str(mine)}
        base = write(self.install / "strata-inkling-gguf.json", cfg)
        prof["base"] = str(base)
        self.assertIn(f"--dspark file missing: {mine}", S.missing(prof))
        write(mine, {})
        self.assertEqual(S.missing(prof), [])
        run = S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)
        self.assertEqual(S.arg_value(run["args"], "--dspark"), str(mine))
        prof["values"]["drafting"] = "off"                 # the file is kept in the profile but not passed
        run = S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)
        self.assertNotIn("--dspark", run["args"])
        self.assertEqual(S.arg_value(run["args"], "--draft"), "off")
        self.assertEqual(run["args"].count("--draft"), 1)

    def test_drafting_off_on_dspark_base(self):
        cfg = json.loads(self.base.read_text())          # official "drafting": "dspark", no --draft in args
        prof = S.new_profile(self.base, cfg)
        prof["values"] = {"drafting": "off"}
        run = S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)
        self.assertEqual(S.arg_value(run["args"], "--draft"), "off")
        self.assertNotIn("--dspark", run["args"])

    def test_engine_options(self):
        cfg = self._gguf_base()
        prof = S.new_profile(self.base, cfg)
        prof["values"] = {"kv": "k8v4", "kv_offload": "on", "vram_reserve": "512", "cpu_threads": "12",
                          "chunk": "1024", "exact": "0"}
        S.validate(prof)
        run = S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)
        for flag, v in (("--kv", "k8v4"), ("--kv-offload", "on"), ("--vram-reserve-mib", "512"),
                        ("--cpu-threads", "12"), ("--chunk", "1024"), ("--draft", "off")):
            self.assertEqual(S.arg_value(run["args"], flag), v, flag)
        self.assertEqual(run["env"], {"STRATA_INK_EXACT": "0"})
        for bad in ({"kv": "q4"}, {"kv_offload": "yes"}, {"cpu_threads": "0"}, {"chunk": "x"},
                    {"vram_reserve": "-1"}, {"exact": "2"}, {"dspark": "--draft"}, {"dspark": " "}):
            with self.assertRaises(S.ShapeProfileError, msg=str(bad)):
                S.validate(dict(prof, values=bad))

    def _run(self, cfg, values):
        prof = dict(S.new_profile(self.base, cfg), values=values)
        S.validate(prof)
        return S.run_config(prof, cfg, log_path=self.tmp / "e.log", control=None)

    def test_dflash2_drafter_choices(self):
        cfg = self._gguf_base()
        run = self._run(cfg, {"drafting": "dflash2"})
        self.assertNotIn("--draft", run["args"])              # the control server writes --draft dflash2 (+ beam/adapt)
        self.assertEqual(run["drafting"], "dflash2")
        self.assertEqual(run["env"], {"STRATA_INK_DFLASH2": S.DFLASH2_DEFAULT})
        self.assertEqual(S.DFLASH2_DEFAULT, r"E:\Model\models\inkling-2-mini\dflash2.safetensors")
        mine = str(self.tmp / "d" / "dflash2.safetensors")
        run = self._run(cfg, {"drafting": "on", "dflash2": mine, "draft_beam": "2", "draft_adapt": "off"})
        self.assertEqual(S.arg_value(run["args"], "--draft"), "on")
        self.assertEqual(run["args"].count("--draft"), 1)
        self.assertEqual(run["env"]["STRATA_INK_DFLASH2"], mine)
        self.assertNotIn("draft_beam", run)                    # --draft on: the control server adds no window options
        run = self._run(cfg, {"drafting": "dflash2", "draft_beam": "2", "draft_adapt": "off"})
        self.assertEqual((run["draft_beam"], run["draft_adapt"]), (2, False))
        run = self._run(cfg, {"drafting": "auto"})
        self.assertNotIn("--draft", run["args"])
        self.assertNotIn("STRATA_INK_DFLASH2", run.get("env", {}))
        prof = dict(S.new_profile(self.base, cfg), values={"drafting": "on", "dflash2": mine})
        base = write(self.install / "strata-inkling-gguf.json", cfg)
        prof["base"] = str(base)
        self.assertIn(f"STRATA_INK_DFLASH2 file missing: {mine}", S.missing(prof))
        for bad in ({"draft_beam": "0"}, {"draft_beam": "9"}, {"draft_adapt": "yes"}, {"drafting": "mtp"}):
            with self.assertRaises(S.ShapeProfileError, msg=str(bad)):
                S.validate(dict(prof, values=bad))

    def test_experts_context_parallel(self):
        cfg = self._gguf_base()
        run = self._run(cfg, {"vram_experts": "8.5", "ram_experts": "0", "context": "100000", "parallel": "16"})
        self.assertEqual(S.arg_value(run["args"], "--vram-experts-gb"), "8.5")
        self.assertEqual(S.arg_value(run["args"], "--ram-experts-gb"), "0")
        self.assertEqual(run["user_args"], ["--vram-experts-gb", "8.5", "--ram-experts-gb", "0"])   # kept by the control server
        self.assertEqual(S.arg_value(run["args"], "--max-context"), "100000")
        self.assertEqual(run["parallel"], 16)
        run = self._run(cfg, {"ram_experts": "off"})
        self.assertNotIn("--ram-experts-gb", run["args"])
        self.assertNotIn("user_args", run)
        self.assertEqual(S.arg_value(run["args"], "--vram-experts-gb"), "7.11")   # the official value stays
        run = self._run(cfg, {"vram_experts": "off", "ram_experts": "off"})   # both left out: the engine fills VRAM itself (#6998)
        self.assertNotIn("--vram-experts-gb", run["args"])
        self.assertNotIn("--ram-experts-gb", run["args"])
        self.assertNotIn("user_args", run)
        for bad in ({"vram_experts": "x"}, {"vram_experts": "-1"}, {"ram_experts": "inf"},
                    {"context": "2048"}, {"context": "300000"}, {"parallel": "65"}, {"parallel": "0"}):
            with self.assertRaises(S.ShapeProfileError, msg=str(bad)):
                S.validate(dict(S.new_profile(self.base, cfg), values=bad))

    def test_turbo_and_vision(self):
        cfg = self._gguf_base()
        run = self._run(cfg, {"turbo": "turbo-max", "vision_reader": "gpu"})
        self.assertIn("--turbo-max", run["args"])
        self.assertNotIn("--turbo", run["args"])
        self.assertEqual(S.arg_value(run["args"], "--vision-reader"), "gpu")
        prof = dict(S.new_profile(self.base, run), values={"turbo": "turbo"})
        self.assertEqual(S.effective(prof, run)["turbo"], ("turbo", "profile"))
        again = S.run_config(prof, run, log_path=self.tmp / "e.log", control=None)
        self.assertEqual([a for a in again["args"] if a.startswith("--turbo")], ["--turbo"])
        self.assertEqual(S.arg_value(again["args"], "--draft"), "off")   # the bare flag took no value with it
        self.assertEqual(S.effective(dict(prof, values={}), run)["turbo"], ("turbo-max", "official"))
        run = self._run(cfg, {"turbo": "off", "vision": "off"})
        self.assertFalse([a for a in run["args"] if a.startswith("--turbo")])
        self.assertNotIn("--vision", run["args"])
        other = self.tmp / "m" / "other-vision.strata"
        prof = dict(S.new_profile(self.base, cfg), values={"vision": str(other)})
        self.assertIn(f"--vision file missing: {other}", S.missing(prof))
        write(other, {})
        self.assertEqual(S.missing(prof), [])
        for bad in ({"turbo": "on"}, {"vision_reader": "npu"}, {"vision": "--x"}):
            with self.assertRaises(S.ShapeProfileError, msg=str(bad)):
                S.validate(dict(prof, values=bad))

    def test_kv_first_and_tail_skip_env(self):
        cfg = self._gguf_base()
        run = self._run(cfg, {"kv_first": "1", "tail_skip": "turbo-max", "turbo": "turbo"})
        self.assertEqual(run["env"]["STRATA_INK_KV_FIRST"], "1")
        self.assertEqual(run["env"]["STRATA_INK_TAIL_SKIP"], "turbo-max")
        self.assertIn("--turbo", run["args"])                  # both written; the engine lets the variable win
        run = self._run(cfg, {"tail_skip": "off"})
        self.assertEqual(run["env"], {"STRATA_INK_TAIL_SKIP": "off"})
        run = self._run(cfg, {})
        self.assertNotIn("STRATA_INK_KV_FIRST", run.get("env", {}))
        self.assertNotIn("STRATA_INK_TAIL_SKIP", run.get("env", {}))
        prof = dict(S.new_profile(self.base, cfg), values={})
        self.assertEqual(S.effective(prof, {**cfg, "env": {"STRATA_INK_TAIL_SKIP": "turbo"}})["tail_skip"],
                         ("turbo", "official"))
        self.assertEqual(S.option("inkling2", "tail_skip")["choices"], ["off", "turbo", "turbo-max"])
        self.assertTrue(S.option("inkling2", "kv_first")["value_unsure"])
        for bad in ({"tail_skip": "on"}, {"tail_skip": "rank=4"}, {"kv_first": "1\n"}):
            with self.assertRaises(S.ShapeProfileError, msg=str(bad)):
                S.validate(dict(prof, values=bad))

    def test_inkling_groups(self):
        groups = S.grouped("inkling2")
        self.assertEqual([g for g, _ in groups],
                         ["1 Context & KV", "2 Experts", "3 Drafting", "4 Speed", "5 Vision", "6 Server"])
        keys = {g: [o["key"] for o in opts] for g, opts in groups}
        self.assertEqual(keys["1 Context & KV"], ["context", "kv", "kv_offload", "vram_reserve", "kv_first"])
        self.assertEqual(keys["4 Speed"], ["turbo", "tail_skip"])
        self.assertEqual(keys["6 Server"], ["parallel", "port"])
        self.assertEqual(sorted(k for v in keys.values() for k in v), sorted(o["key"] for o in S.options("inkling2")))
        self.assertIsNone(S.grouped("hy4"))                   # Hy4's page keeps its plain list
        self.assertEqual(S.flag_name(S.option("inkling2", "turbo")), "--turbo | --turbo-max")
        self.assertEqual(S.flag_name(S.option("inkling2", "port")), "port (config)")
        self.assertEqual(S.flag_name(S.option("inkling2", "kv_first")), "STRATA_INK_KV_FIRST")
        cfg = self._gguf_base()
        prof = dict(S.new_profile(self.base, cfg), values={"context": "65536"})
        self.assertEqual(S.default_value(prof, cfg, "context"), "32768")       # the official config's, not yours
        self.assertEqual(S.default_value(prof, cfg, "dflash2"), S.DFLASH2_DEFAULT)
        self.assertIsNone(S.default_value(prof, cfg, "kv_first"))

    def test_set_arg(self):
        self.assertEqual(S.set_arg(["--a", "1", "--b"], "--a", "2"), ["--a", "2", "--b"])
        self.assertEqual(S.set_arg(["--b"], "--a", "2"), ["--b", "--a", "2"])
        self.assertEqual(S.set_arg(["--a", "1", "--b"], "--a", None), ["--b"])


class Qwen4Shape(unittest.TestCase):
    """Qwen4-35B-A3B on the q4_lite shape: the two official run configs as control 0.1.74.2's setup writes them
    (E:\\strata\\install\\strata-qwen4-35b-a3b-compact.json and -ud-iq3_xxs.json, 2026-12-04), with temp paths."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        comp = self.tmp / "components" / "control"
        write(comp / "0.1.74.2" / "serve" / "server.py", {})
        write(comp / "0.1.74.2" / "python" / "python.exe", {})
        write(comp / "active.json", {"version": "0.1.74.2", "folder": "0.1.74.2"})
        self.control = comp / "0.1.74.2"
        m = self.tmp / "models" / "qwen4-35b-a3b"
        self.strata = write(m / "Qwen4-35B-A3B-Compact.strata", {})
        self.ple = write(m / "Qwen4-35B-A3B-PLE-Q8_0.gguf", {})
        self.mtp = write(m / "Qwen4-35B-A3B-MTP.strata", {})
        self.trunk = write(m / "trunk40-UD-IQ3_XXS.gguf", {})
        self.ple2 = write(m / "Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf", {})
        self.rt = m / "mtp-rt"
        write(self.rt / "dense.txt", {})
        (self.tmp / "tok").mkdir()
        self.install = self.tmp / "install"
        a = ["--model", str(self.strata), "--ple-gguf", str(self.ple), "--max-ctx", "131072", "--kv", "int8"]
        self.compact = write(self.install / "strata-qwen4-35b-a3b-compact.json", {
            "exe": "component:strata-q4-lite/strata-q4-lite", "args": a, "cwd": str(self.control),
            "tokenizer": str(self.tmp / "tok"), "model_name": "qwen4-35b-a3b-compact", "arch": "qwen4exp_q4_lite",
            "port": 8080, "drafting": "off", "effort": "high", "thinking": "on", "qwen4_mtp": str(self.mtp),
            "qwen4_mtp_mode": "auto", "gpu": 0, "args_written": list(a)})
        g = ["--pack", str(self.tmp / "pack"), "--native", str(self.trunk), "--native-dense-gguf", str(self.trunk),
             "--ple-gguf", str(self.ple2), "--kv", "int8", "--spec", "2", "--max-context", "131072", "--kv-resident", "16384"]
        self.gguf = write(self.install / "strata-qwen4-35b-a3b-ud-iq3_xxs.json", {
            "exe": "component:strata-q4-lite", "args": g, "cwd": str(self.control), "tokenizer": str(self.tmp / "tok"),
            "model_name": "qwen4-35b-a3b-ud-iq3_xxs", "arch": "qwen4exp_q4_lite", "port": 8080, "drafting": "off",
            "effort": "high", "thinking": "on", "qwen4_mtp": str(self.rt), "qwen4_mtp_mode": "auto",
            "qwen4_mtp_spec": 3, "args_written": list(g)})

    def prof(self, base, **values):
        p = S.new_profile(base, S._read(base))
        p["values"] = values
        S.validate(p)
        return p

    def run_cfg(self, base, **values):
        return S.run_config(self.prof(base, **values), S._read(base), log_path=self.tmp / "e.log",
                            control=S.control_dir(S._read(base), self.tmp / "components"))

    def test_both_configs_are_q4_lite_and_seeded(self):
        self.assertEqual(S.shape_of(S._read(self.compact)), "q4_lite")      # exe with a program suffix
        self.assertEqual(S.shape_of(S._read(self.gguf)), "q4_lite")
        self.assertIsNone(S.shape_of({"exe": "component:strata-engine", "arch": "qwen4exp"}))     # Flash-Next stays out
        made = S.seed(self.tmp / "profiles", self.tmp / "state", S.find_bases([self.install]))
        names = sorted(S.load(p)["name"] for p in made)
        self.assertEqual(names, ["Qwen4-35B-A3B COMPACT", "Qwen4-35B-A3B UD-IQ3_XXS"])

    def test_official_values_and_default_run_config(self):
        for base, ple, spec in ((self.compact, "q8", None), (self.gguf, None, "3")):   # the GGUF build's --ple-gguf is shard 2
            eff = S.effective(self.prof(base), S._read(base))
            self.assertEqual({k: v[0] for k, v in eff.items()},
                             {"context": "131072", "kv": "int8", "effort": "high", "loop": "off", "mtp": "auto", "port": "8080",
                              "ple": ple, "tier": None, "vram_budget": None, "vram_reserve": None, "vision": "off",
                              "parallel": None, "expert_cache": None, "conv_cache_mib": None, "conv_cache_slots": None,
                              "spec": spec, "spec_min_p": None,
                              "lookup_chain": None, "mtp_q4": None, "q4_drafter": "off", **{k: None for k in S.SAMPLING_RULES}})
            run = self.run_cfg(base)
            official = S._read(base)
            self.assertEqual({k for k in set(run) | set(official) if run.get(k) != official.get(k)}, {"log"})
        self.assertEqual(self.run_cfg(self.gguf)["qwen4_mtp_spec"], 3)          # kept from the official config

    def test_context_flag_per_build_and_strata_clamp(self):
        c = self.run_cfg(self.compact, context="1048576")
        self.assertEqual(S.arg_value(c["args"], "--max-ctx"), "524288")      # a .strata build takes up to 512K
        self.assertNotIn("--max-context", c["args"])
        self.assertEqual(c["args_written"], c["args"])
        g = self.run_cfg(self.gguf, context="1048576")
        self.assertEqual(S.arg_value(g["args"], "--max-context"), "1048576")
        self.assertNotIn("--max-ctx", g["args"])
        self.assertEqual(S.arg_value(self.run_cfg(self.compact, context="262144")["args"], "--max-ctx"), "262144")

    def test_kv_effort_thinking(self):
        c = self.run_cfg(self.compact, kv="q4_0", effort="off")
        self.assertEqual(S.arg_value(c["args"], "--kv"), "q4_0")
        self.assertEqual((c["effort"], c["thinking"]), ("off", "off"))
        c = self.run_cfg(self.compact, effort="xhigh")
        self.assertEqual((c["effort"], c["thinking"]), ("xhigh", "on"))
        with self.assertRaises(S.ShapeProfileError):
            self.prof(self.compact, effort="medium")

    def test_mtp_off_auto_on(self):
        c = self.run_cfg(self.compact, mtp="off")
        self.assertNotIn("qwen4_mtp", c)
        self.assertNotIn("qwen4_mtp_mode", c)
        self.assertNotIn("--mtp", c["args"])                                   # serve makes the flags, never args
        c = self.run_cfg(self.compact, mtp="on")
        self.assertEqual((c["qwen4_mtp"], c["qwen4_mtp_mode"]), (str(self.mtp), "on"))
        # a base without the key: the sidecar beside the model is found (.strata: MTP.strata, GGUF: mtp-rt)
        for base, want in ((self.compact, self.mtp), (self.gguf, self.rt)):
            cfg = S._read(base)
            cfg.pop("qwen4_mtp")
            cfg.pop("qwen4_mtp_mode")
            write(base, cfg)
            self.assertEqual(S.effective(self.prof(base), cfg)["mtp"][0], "off")
            run = self.run_cfg(base, mtp="auto")
            self.assertEqual((run["qwen4_mtp"], run["qwen4_mtp_mode"]), (str(want), "auto"))

    def test_loop_on_off_and_missing(self):
        p = self.prof(self.compact, loop="on")
        self.assertTrue(any("Loop file not found" in x for x in S.missing(p, self.tmp / "components")))
        loop = write(self.strata.parent / "Qwen4-35B-A3B-Loop.safetensors", {})
        c = self.run_cfg(self.compact, loop="on")
        self.assertEqual((c["qwen4_loop"], c["loop_direct_t1"]), (str(loop), True))
        self.assertEqual(S.missing(p, self.tmp / "components"), [])
        cfg = S._read(self.compact)                                            # an old config with Loop flags in args
        cfg.update(qwen4_loop=str(loop), loop_direct_t1=True)
        cfg["args"] = cfg["args"] + ["--loop-adapter", str(loop), "--loop-passes", "2", "--loop-direct-t1"]
        write(self.compact, cfg)
        self.assertEqual(S.effective(self.prof(self.compact), cfg)["loop"][0], "on")
        c = self.run_cfg(self.compact, loop="off")
        self.assertNotIn("qwen4_loop", c)
        self.assertNotIn("loop_direct_t1", c)
        self.assertFalse(any(a.startswith("--loop") for a in c["args"]))

    def test_missing_model_and_mtp(self):
        self.assertEqual(S.missing(self.prof(self.compact), self.tmp / "components"), [])
        self.mtp.unlink()
        self.assertTrue(any("qwen4_mtp missing" in x for x in S.missing(self.prof(self.compact), self.tmp / "components")))
        self.assertEqual(S.missing(self.prof(self.compact, mtp="off"), self.tmp / "components"), [])
        self.strata.unlink()
        self.assertTrue(any("--model file missing" in x for x in S.missing(self.prof(self.compact, mtp="off"), self.tmp / "components")))

    def test_launch_uses_active_control(self):
        cfg = S._read(self.compact)
        self.assertEqual(S.control_dir(cfg, self.tmp / "components"), self.control)
        cmd = S.launch_command(self.control, self.tmp / "run.json", 8080)
        self.assertEqual(cmd[1:3], [str(self.control / "serve" / "server.py"), "--engine"])


class Qwen4LaunchOptions(Qwen4Shape):
    """The strata launch 0.2.27 options on the q4_lite shape: --parallel, --ple, --tier, --vram-budget-gib, --vision
    (control 0.1.74.2 strata_cli/launch/cmd.py:141-178, runner.py:349-354, settings.py:451-455)."""

    def comps(self):
        return self.tmp / "components"

    def test_unset_writes_nothing(self):
        for base in (self.compact, self.gguf):
            run, official = self.run_cfg(base), S._read(base)
            self.assertEqual({k for k in set(run) | set(official) if run.get(k) != official.get(k)}, {"log"})
            for key in ("parallel", "ple", "tier", "vram_budget", "vram_budget_gib", "vision", "pictures"):
                self.assertNotIn(key, run)
            for flag in ("--parallel", "--batch", "--ple", "--tier", "--vram-budget", "--vram-budget-gib", "--vision", "--vision-device"):
                self.assertNotIn(flag, run["args"])

    def test_parallel(self):
        for n in ("1", "4", "16"):
            c = self.run_cfg(self.gguf, parallel=n)
            self.assertEqual(c["parallel"], int(n))
            self.assertNotIn("--parallel", c["args"])                         # serve makes it --batch N
            self.assertEqual(S.effective(self.prof(self.gguf, parallel=n), S._read(self.gguf))["parallel"], (n, "profile"))
        for bad in ("0", "17", "x", "auto"):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.gguf, parallel=bad)

    def test_ple_choices_swap_the_file(self):
        q4 = write(self.ple.parent / "Qwen4-35B-A3B-PLE-Q4.gguf", {})
        for word, want in (("q4", q4), ("q8", self.ple)):
            c = self.run_cfg(self.compact, ple=word)
            self.assertEqual(S.arg_value(c["args"], "--ple-gguf"), str(want))
            self.assertEqual(c["args"].count("--ple-gguf"), 1)
            self.assertEqual(c["args_written"], c["args"])
            self.assertNotIn("ple", c)
            self.assertEqual(S.missing(self.prof(self.compact, ple=word), self.comps()), [])
        c = S._read(self.compact)                                             # an official config with the Q4 table reads as q4
        c["args"] = S.set_arg(c["args"], "--ple-gguf", str(q4))
        self.assertEqual(S.effective(self.prof(self.compact), c)["ple"][0], "q4")
        g = self.run_cfg(self.gguf, ple="q4")                                 # GGUF build: shard 2 stays
        self.assertEqual(S.arg_value(g["args"], "--ple-gguf"), str(self.ple2))
        with self.assertRaises(S.ShapeProfileError):
            self.prof(self.compact, ple="q4_k_m")

    def test_ple_missing_file_is_named(self):
        miss = S.missing(self.prof(self.compact, ple="q4"), self.comps())
        self.assertEqual(len(miss), 1)
        self.assertIn("PLE table q4 missing", miss[0])
        self.assertIn("Qwen4-35B-A3B-PLE-Q4.gguf", miss[0])
        self.assertEqual(S.missing(self.prof(self.compact, ple="q8"), self.comps()), [])
        self.ple.unlink()
        self.assertTrue(any("PLE table q8 missing" in x for x in S.missing(self.prof(self.compact, ple="q8"), self.comps())))
        self.assertTrue(any("--ple-gguf file missing" in x for x in S.missing(self.prof(self.compact), self.comps())))
        self.ple2.unlink()                                                    # GGUF build: shard 2 is not a PLE choice
        miss = S.missing(self.prof(self.gguf, ple="q4"), self.comps())
        self.assertTrue(any("--ple-gguf file missing" in x for x in miss))
        self.assertFalse(any("PLE table q4 missing" in x for x in miss))

    def test_ple_on_a_gguf_build_is_refused_not_ignored(self):
        """item 49: the UD GGUF builds read the table from shard 2 (control 0.1.75.0 setup.py install_qwen4_gguf: "--ple does
        not apply to {model}: its second file holds the PLE table"); a q4/q8 choice there is said, not kept silently."""
        write(self.ple.parent / "Qwen4-35B-A3B-PLE-Q4.gguf", {})
        for word in ("q4", "q8"):
            g = self.run_cfg(self.gguf, ple=word, expert_cache="4500")
            self.assertEqual(S.arg_value(g["args"], "--ple-gguf"), str(self.ple2))     # nothing swapped
            self.assertEqual(g["args"].count("--ple-gguf"), 1)
            self.assertEqual(g["args"].count("--expert-cache"), 1)                     # args_written is the copy, not a repeat
            self.assertEqual(g["args_written"], g["args"])
            miss = S.missing(self.prof(self.gguf, ple=word), self.comps())
            self.assertEqual(len(miss), 1, miss)
            self.assertIn(f"PLE table {word}: does not apply to the UD GGUF builds", miss[0])
            self.assertIn(self.ple2.name, miss[0])
            self.assertIn("back to official", miss[0])
        self.assertEqual(S.missing(self.prof(self.gguf), self.comps()), [])            # unset: the official shard, no word
        self.assertEqual(S.missing(self.prof(self.compact, ple="q8"), self.comps()), [])  # a .strata build swaps it

    def test_tier_and_vram_budget_are_inert(self):
        for t in ("auto", "A", "B", "C"):
            p = self.prof(self.compact, tier=t, vram_budget="10")
            self.assertEqual(S.effective(p, S._read(self.compact))["tier"], (t, "profile"))
            run, official = self.run_cfg(self.compact, tier=t, vram_budget="10"), S._read(self.compact)
            self.assertEqual({k for k in set(run) | set(official) if run.get(k) != official.get(k)}, {"log"})
        for bad in ({"tier": "D"}, {"tier": "a"}, {"vram_budget": "0"}, {"vram_budget": "x"}):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.compact, **bad)
        self.assertEqual(S.flag_name(S.option("q4_lite", "tier")), "--tier (not used)")

    def gguf_with_vision(self, *extra):
        vis = write(self.trunk.parent / "mmproj-BF16.gguf", {})
        cfg = S._read(self.gguf)
        cfg["args"] = cfg["args"] + ["--vision", str(vis), *extra]
        cfg["args_written"] = list(cfg["args"])
        write(self.gguf, cfg)
        return vis

    def test_vision_mapping(self):
        vis = self.gguf_with_vision("--vision-max-pixels", "1048576")
        cfg = S._read(self.gguf)
        self.assertEqual(S.effective(self.prof(self.gguf), cfg)["vision"][0], "on")
        off = self.run_cfg(self.gguf, vision="off")
        for flag in S.Q4_VISION_FLAGS:
            self.assertNotIn(flag, off["args"])
        self.assertNotIn("1048576", off["args"])
        self.assertEqual(off["args_written"], off["args"])
        on = self.run_cfg(self.gguf, vision="on")
        self.assertEqual(on["args"], cfg["args"])                             # on: what setup wrote
        for dev in ("gpu", "cpu"):                                            # GGUF: no --vision-device (a Ling-3.2 engine option)
            c = self.run_cfg(self.gguf, vision=dev)
            self.assertEqual(S.arg_value(c["args"], "--vision"), str(vis))
            self.assertNotIn("--vision-device", c["args"])
            self.assertEqual(c["args"], cfg["args"])                          # --vision already there: nothing added
            self.assertEqual(S.effective(self.prof(self.gguf), S._read(self.gguf))["vision"][0], "on")
        for key in ("pictures", "vision"):                                    # no section added beside an official --vision
            self.assertNotIn(key, self.run_cfg(self.gguf, vision="gpu"))
        c = S._read(self.gguf)
        c["args"] = S.set_arg(c["args"], "--vision-device", "cpu")
        self.assertEqual(S.effective(self.prof(self.gguf), c)["vision"][0], "cpu")
        with self.assertRaises(S.ShapeProfileError):
            self.prof(self.gguf, vision="auto")

    def test_vision_without_file(self):
        for dev in ("gpu", "cpu", "on"):                                      # no --vision: nothing is added
            c = self.run_cfg(self.compact, vision=dev)
            self.assertNotIn("--vision", c["args"])
            self.assertNotIn("--vision-device", c["args"])
            self.assertTrue(any(f"Pictures {dev}" in x for x in S.missing(self.prof(self.compact, vision=dev), self.comps())))
        self.assertEqual(S.missing(self.prof(self.compact, vision="off"), self.comps()), [])

    def test_vision_off_skips_a_missing_vision_file(self):
        vis = self.gguf_with_vision()
        vis.unlink()
        self.assertTrue(any("--vision file missing" in x for x in S.missing(self.prof(self.gguf), self.comps())))
        self.assertFalse(any("--vision" in x for x in S.missing(self.prof(self.gguf, vision="off"), self.comps())))

    def test_groups(self):
        heads = [h for h, _ in S.grouped("q4_lite")]
        self.assertEqual(heads, sorted(heads))
        keys = {h: [o["key"] for o in g] for h, g in S.grouped("q4_lite")}
        self.assertEqual(keys["4 Memory"], ["ple", "tier", "vram_budget", "vram_reserve", "expert_cache",
                                            "conv_cache_mib", "conv_cache_slots"])
        self.assertEqual(keys["5 Vision"], ["vision"])
        self.assertEqual(keys["6 Server"], ["parallel", "port"])


class Qwen4VramReserve(Qwen4Shape):
    """VRAM reserve MiB on the q4_lite shape: --vram-reserve-mib on the GGUF build (setup writes 512, control 0.1.74.2
    qwen4_family.GGUF_RUN_ARGS), --vram-reserve on the .strata builds (qwen4_family.VRAM_RESERVE_FLAG)."""

    def gguf_with_reserve(self):
        cfg = S._read(self.gguf)                                              # as the real UD-IQ3_XXS config: before --kv
        i = cfg["args"].index("--kv")
        cfg["args"] = cfg["args"][:i] + ["--vram-reserve-mib", "512"] + cfg["args"][i:]
        cfg["args_written"] = list(cfg["args"])
        write(self.gguf, cfg)

    def test_gguf_profile_value_replaces_official(self):
        self.gguf_with_reserve()
        c = self.run_cfg(self.gguf, vram_reserve="360")
        self.assertEqual(c["args"].count("--vram-reserve-mib"), 1)
        self.assertEqual(S.arg_value(c["args"], "--vram-reserve-mib"), "360")
        self.assertNotIn("512", c["args"])
        self.assertNotIn("--vram-reserve", c["args"])
        official = S._read(self.gguf)["args"]
        i = official.index("--vram-reserve-mib")
        self.assertEqual(c["args"], official[:i + 1] + ["360"] + official[i + 2:])    # in place, nothing else moves
        self.assertEqual(c["args_written"], c["args"])
        self.assertEqual(S.effective(self.prof(self.gguf, vram_reserve="360"), S._read(self.gguf))["vram_reserve"],
                         ("360", "profile"))

    def test_unset_keeps_official_512(self):
        self.gguf_with_reserve()
        c = self.run_cfg(self.gguf)
        self.assertEqual(c["args"], S._read(self.gguf)["args"])
        self.assertEqual(c["args"].count("--vram-reserve-mib"), 1)
        self.assertEqual(S.arg_value(c["args"], "--vram-reserve-mib"), "512")
        self.assertEqual(S.effective(self.prof(self.gguf), S._read(self.gguf))["vram_reserve"], ("512", "official"))
        self.assertEqual(S.default_value(self.prof(self.gguf), S._read(self.gguf), "vram_reserve"), "512")
        c = self.run_cfg(self.compact)                                        # .strata build without it: nothing written
        self.assertNotIn("--vram-reserve", c["args"])
        self.assertNotIn("--vram-reserve-mib", c["args"])

    def test_strata_build_uses_its_spelling(self):
        c = self.run_cfg(self.compact, vram_reserve="360")
        self.assertEqual(c["args"].count("--vram-reserve"), 1)
        self.assertEqual(S.arg_value(c["args"], "--vram-reserve"), "360")
        self.assertNotIn("--vram-reserve-mib", c["args"])
        self.assertEqual(c["args_written"], c["args"])
        cfg = S._read(self.compact)                                           # an official --vram-reserve is read as the value
        cfg["args"] = S.set_arg(cfg["args"], "--vram-reserve", "1536")
        self.assertEqual(S.effective(self.prof(self.compact), cfg)["vram_reserve"], ("1536", "official"))

    def test_gguf_without_official_value_uses_mib_spelling(self):
        self.gguf_with_reserve()
        cfg = S._read(self.gguf)
        cfg["args"] = S.set_arg(cfg["args"], "--vram-reserve-mib", None)
        c = S.run_config(self.prof(self.gguf, vram_reserve="0"), cfg, log_path=self.tmp / "e.log", control=None)
        self.assertEqual(S.arg_value(c["args"], "--vram-reserve-mib"), "0")
        self.assertNotIn("--vram-reserve", c["args"])

    def test_validation_and_name(self):
        for bad in ("-1", "x", "", "1.5"):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.gguf, vram_reserve=bad)
        self.assertEqual(S.flag_name(S.option("q4_lite", "vram_reserve")), "--vram-reserve-mib / --vram-reserve")


class Qwen4DraftWindow(Qwen4Shape):
    """item 49: MTP window (qwen4_mtp_spec), MTP min-p and mtp-q4 (inert: serve strips or fixes them), Lookup chain."""

    def comps(self):
        return self.tmp / "components"

    def test_group_order(self):
        keys = {h: [o["key"] for o in g] for h, g in S.grouped("q4_lite")}
        self.assertEqual(keys["3 Drafting"], ["q4_drafter", "mtp", "spec", "spec_min_p", "lookup_chain", "mtp_q4"])

    def test_spec_is_the_int_key_on_gguf(self):
        self.assertEqual(S.effective(self.prof(self.gguf), S._read(self.gguf))["spec"], ("3", "official"))
        c = self.run_cfg(self.gguf, spec="4")
        self.assertIs(type(c["qwen4_mtp_spec"]), int)
        self.assertEqual(c["qwen4_mtp_spec"], 4)
        self.assertEqual(c["args"], S._read(self.gguf)["args"])               # the plain --spec 2 in args stays (serve swaps it)
        self.assertEqual(self.run_cfg(self.gguf)["qwen4_mtp_spec"], 3)        # unset: the official 3
        self.assertEqual(S.missing(self.prof(self.gguf, spec="4"), self.comps()), [])
        for bad in ("1", "9", "x", "2.5"):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.gguf, spec=bad)

    def test_spec_and_lookup_refused_on_strata(self):
        c = self.run_cfg(self.compact, spec="4", lookup_chain="2")
        self.assertNotIn("qwen4_mtp_spec", c)
        self.assertNotIn("--lookup-chain", c["args"])
        miss = S.missing(self.prof(self.compact, spec="4", lookup_chain="2"), self.comps())
        self.assertTrue(any(x.startswith("MTP window (spec) 4: the .strata builds") for x in miss), miss)
        self.assertTrue(any(x.startswith("Lookup chain 2: the .strata builds' engine has no --lookup-chain") for x in miss), miss)

    def test_lookup_chain_written_once_on_gguf(self):
        self.assertEqual(S.effective(self.prof(self.gguf), S._read(self.gguf))["lookup_chain"], (None, "official"))
        self.assertNotIn("--lookup-chain", self.run_cfg(self.gguf)["args"])
        c = self.run_cfg(self.gguf, lookup_chain="2")
        self.assertEqual(S.arg_value(c["args"], "--lookup-chain"), "2")
        self.assertEqual(c["args"].count("--lookup-chain"), 1)
        self.assertEqual(c["args_written"], c["args"])
        self.assertEqual(S.missing(self.prof(self.gguf, lookup_chain="2"), self.comps()), [])
        for bad in ("-1", "9", "x"):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.gguf, lookup_chain=bad)

    def test_min_p_and_mtp_q4_are_kept_never_written(self):
        for base in (self.gguf, self.compact):
            c = self.run_cfg(base, spec_min_p="0.7", mtp_q4="head")
            self.assertEqual(c["args"], self.run_cfg(base)["args"])
            self.assertNotIn("--spec-min-p", c["args"])
            self.assertNotIn("--mtp-q4", c["args"])
        e = S.effective(self.prof(self.gguf, spec_min_p="0.7", mtp_q4="proj"), S._read(self.gguf))
        self.assertEqual(e["spec_min_p"], ("0.7", "profile"))
        self.assertEqual(e["mtp_q4"], ("proj", "profile"))
        for bad in ("1.5", "-0.1", "x"):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.gguf, spec_min_p=bad)
        with self.assertRaises(S.ShapeProfileError):
            self.prof(self.gguf, mtp_q4="q8")
        self.assertIn("NOT SETTABLE", S.option("q4_lite", "spec_min_p")["help"])
        self.assertIn("cannot read a Q8_0 projection", S.option("q4_lite", "mtp_q4")["help"])
        self.assertEqual(S.flag_name(S.option("q4_lite", "spec_min_p")), "--spec-min-p (serve: 0.5)")


class Qwen4ExpertCache(Qwen4Shape):
    """Expert cache on the q4_lite shape: --expert-cache auto|N on the UD GGUF builds (control 0.1.75.0
    qwen4_family.GGUF_RUN_ARGS writes auto); the .strata builds' engine has no such flag (STRATA_SERVE_FLAGS)."""

    def gguf_with_auto(self):
        cfg = S._read(self.gguf)                                              # as the real UD-IQ3_XXS config
        i = cfg["args"].index("--kv")
        cfg["args"] = cfg["args"][:i] + ["--expert-cache", "auto"] + cfg["args"][i:]
        cfg["args_written"] = list(cfg["args"])
        write(self.gguf, cfg)

    def test_help_says_n_is_a_budget_not_slots(self):
        """item 49: --expert-cache 4500 started as 4636 slots (engine log): N is a budget of N x the largest blob
        (control drafting.py EXPERT_CACHE_SLOTS_PER_N), filled with average-size slots up to what the card holds."""
        h = S.option("q4_lite", "expert_cache")["help"]
        self.assertIn("is not a slot count", h)
        self.assertIn("largest expert blob", h)
        self.assertIn("4500 here gave 4636", h)
        self.assertNotIn("keeps it at N slots", h)

    def test_official_auto_and_unset(self):
        self.gguf_with_auto()
        self.assertEqual(S.effective(self.prof(self.gguf), S._read(self.gguf))["expert_cache"], ("auto", "official"))
        self.assertEqual(self.run_cfg(self.gguf)["args"], S._read(self.gguf)["args"])

    def test_number_replaces_auto_in_place(self):
        self.gguf_with_auto()
        c = self.run_cfg(self.gguf, expert_cache="4475")
        official = S._read(self.gguf)["args"]
        i = official.index("--expert-cache")
        self.assertEqual(c["args"], official[:i + 1] + ["4475"] + official[i + 2:])
        self.assertEqual(c["args_written"], c["args"])
        self.assertEqual(S.effective(self.prof(self.gguf, expert_cache="4475"), S._read(self.gguf))["expert_cache"],
                         ("4475", "profile"))
        self.assertEqual(S.arg_value(self.run_cfg(self.gguf, expert_cache="auto")["args"], "--expert-cache"), "auto")
        self.assertEqual(S.missing(self.prof(self.gguf, expert_cache="4475"), self.tmp / "components"), [])

    def test_gguf_without_flag_gets_it(self):
        c = self.run_cfg(self.gguf, expert_cache="4301")
        self.assertEqual(S.arg_value(c["args"], "--expert-cache"), "4301")
        self.assertEqual(c["args"].count("--expert-cache"), 1)

    def test_strata_build_writes_nothing_and_says_so(self):
        c = self.run_cfg(self.compact, expert_cache="4475")
        self.assertNotIn("--expert-cache", c["args"])
        miss = S.missing(self.prof(self.compact, expert_cache="4475"), self.tmp / "components")
        self.assertEqual(len(miss), 1)
        self.assertIn("no --expert-cache", miss[0])
        self.assertEqual(S.missing(self.prof(self.compact), self.tmp / "components"), [])

    def test_validation(self):
        for good in ("auto", "1", "4475", "10240"):
            self.prof(self.gguf, expert_cache=good)
        for bad in ("0", "10241", "-1", "x", "", "4475.5", "AUTO", "--expert-cache"):
            with self.assertRaises(S.ShapeProfileError):
                self.prof(self.gguf, expert_cache=bad)
        self.assertEqual(S.flag_name(S.option("q4_lite", "expert_cache")), "--expert-cache")
        self.assertEqual(S.option("q4_lite", "expert_cache")["custom"], (1, 10240))


class Qwen4Pictures(Qwen4Shape):
    """Pictures cpu on the UD GGUF build, as control 0.1.74.2 setup.py:11520-11567 (install_qwen4_gguf) writes it: a bare
    --vision where qwen4_family.gguf_engine_args puts it and the run config's "vision" section (strata-vision of the engine
    package, mmproj-BF16.gguf beside the model, the CPU reader).  gpu and the .strata builds are refused by missing()."""

    def setUp(self):
        super().setUp()
        self.eng = self.engine_package("0.1.74-windows-x86_64-cuda-cuda13", "0.1.74")
        self.mmproj = write(self.trunk.parent / "mmproj-BF16.gguf", {})

    def engine_package(self, folder, version, reader=True):
        d = self.tmp / "components" / "shapes" / "q4_lite" / "engine" / folder
        write(d / "engine-component.json", {"id": "strata-q4-lite", "version": version})
        if reader:
            write(d / S.Q4_VISION_EXE, {})
        return d

    def comps(self):
        return self.tmp / "components"

    def test_cpu_adds_bare_vision_and_section(self):
        c = self.run_cfg(self.gguf, vision="cpu")
        official = S._read(self.gguf)["args"]
        i = official.index("--spec")
        self.assertEqual(c["args"], official[:i] + ["--vision"] + official[i:])     # before --spec, as gguf_engine_args
        self.assertEqual(c["args"].count("--vision"), 1)
        self.assertIsNone(S.arg_value(c["args"], "--vision"))                       # bare: no file after it
        self.assertNotIn("--vision-device", c["args"])
        self.assertEqual(c["args_written"], c["args"])
        vis = c["vision"]
        self.assertEqual(set(vis), {"exe", "mmproj", "model", "gpu", "max_tokens", "threads"})
        self.assertEqual(vis["exe"], str(self.eng / S.Q4_VISION_EXE))
        self.assertEqual(vis["mmproj"], str(self.mmproj))
        self.assertEqual(vis["model"], str(self.trunk))
        self.assertIs(vis["gpu"], False)
        self.assertEqual(vis["max_tokens"], 300)
        self.assertTrue(1 <= vis["threads"] <= 16)
        self.assertEqual(S.missing(self.prof(self.gguf, vision="cpu"), self.comps()), [])
        self.assertEqual(S.effective(self.prof(self.gguf), S._read(self.gguf))["vision"], ("off", "official"))

    def test_bf16_only_and_missing_file_named(self):
        self.mmproj.unlink()
        write(self.trunk.parent / "mmproj-F16.gguf", {})                    # no fallback to F16
        c = self.run_cfg(self.gguf, vision="cpu")
        self.assertNotIn("--vision", c["args"])
        self.assertNotIn("vision", c)
        miss = S.missing(self.prof(self.gguf, vision="cpu"), self.comps())
        self.assertEqual(len(miss), 1)
        self.assertIn("picture reader file missing: " + str(self.trunk.parent / "mmproj-BF16.gguf"), miss[0])

    def test_reader_program_missing(self):
        (self.eng / S.Q4_VISION_EXE).unlink()
        self.assertNotIn("vision", self.run_cfg(self.gguf, vision="cpu"))
        miss = S.missing(self.prof(self.gguf, vision="cpu"), self.comps())
        self.assertEqual(miss, [f"Pictures cpu: picture reader program missing: {self.eng / S.Q4_VISION_EXE}"])
        (self.eng / "engine-component.json").unlink()                       # no engine package at all
        self.assertTrue(any("no q4_lite engine package found" in x
                            for x in S.missing(self.prof(self.gguf, vision="cpu"), self.comps())))

    def test_newest_engine_package(self):
        newer = self.engine_package("0.1.80-windows-x86_64-cuda-cuda13", "0.1.80")
        self.engine_package("0.1.9-windows-x86_64-cuda-cuda13", "0.1.9")
        self.assertEqual(self.run_cfg(self.gguf, vision="cpu")["vision"]["exe"], str(newer / S.Q4_VISION_EXE))

    def test_gpu_is_refused_and_writes_nothing(self):
        c = self.run_cfg(self.gguf, vision="gpu")
        self.assertEqual(c["args"], S._read(self.gguf)["args"])
        self.assertNotIn("vision", c)
        miss = S.missing(self.prof(self.gguf, vision="gpu"), self.comps())
        self.assertEqual(len(miss), 1)
        self.assertIn("Pictures gpu: Strata's Qwen4 setup writes only the CPU picture reader", miss[0])

    def test_strata_build_says_gguf_can(self):
        for dev in ("cpu", "gpu", "on"):
            c = self.run_cfg(self.compact, vision=dev)
            self.assertNotIn("--vision", c["args"])
            self.assertNotIn("vision", c)
            miss = S.missing(self.prof(self.compact, vision=dev), self.comps())
            self.assertEqual(len(miss), 1)
            self.assertIn(f"Pictures {dev}: the .strata builds of Qwen4 read no pictures yet", miss[0])
            self.assertIn("the UD GGUF builds can (Pictures cpu)", miss[0])

    def test_on_without_reader_points_to_cpu(self):
        miss = S.missing(self.prof(self.gguf, vision="on"), self.comps())
        self.assertEqual(len(miss), 1)
        self.assertIn("set Pictures to cpu to add it", miss[0])

    def setup_written(self):
        cfg = S._read(self.gguf)                                              # as setup writes it with pictures on
        cfg["args"] = S._insert_bare_vision(cfg["args"])
        cfg["args_written"] = list(cfg["args"])
        cfg["vision"] = S.q4_vision_section(cfg, self.comps())
        write(self.gguf, cfg)
        return cfg

    def test_off_takes_flag_and_section_out(self):
        cfg = self.setup_written()
        self.assertEqual(S.effective(self.prof(self.gguf), cfg)["vision"][0], "on")
        off = self.run_cfg(self.gguf, vision="off")
        self.assertNotIn("--vision", off["args"])
        self.assertNotIn("vision", off)                                       # serve would put --vision back for a section
        self.assertEqual(off["args_written"], off["args"])
        for dev in ("cpu", "on"):                                             # already there: kept as setup wrote it
            c = self.run_cfg(self.gguf, vision=dev)
            self.assertEqual(c["args"], cfg["args"])
            self.assertEqual(c["vision"], cfg["vision"])
            self.assertEqual(S.missing(self.prof(self.gguf, vision=dev), self.comps()), [])

    def test_official_section_with_missing_mmproj(self):
        self.setup_written()
        self.mmproj.unlink()
        miss = S.missing(self.prof(self.gguf), self.comps())
        self.assertEqual(miss, [f"vision mmproj missing: {self.mmproj}"])


class Qwen4Sampling(Qwen4Shape):
    """"7 Sampling": the run config's "sampling" block, checked as control 0.1.75.0 server_parts/http_api.py
    sampling_defaults_from_config checks it."""

    GOOD = {"temperature": ["0", "0.7", "1", "2.5"], "top_p": ["0.0001", "0.8", "1"], "top_k": ["1", "20", "64", "20.0"],
            "min_p": ["0", "0.05", "1"], "presence_penalty": ["0", "1.5"], "repetition_penalty": ["0.5", "1", "1.1"],
            "frequency_penalty": ["0", "0.3"], "penalty_last_n": ["0", "64"], "seed": ["1", "42"]}
    BAD = {"temperature": ["-0.1", "x", "nan", "inf"], "top_p": ["0", "1.01", "-1"], "top_k": ["0", "65", "20.5", "-1"],
           "min_p": ["-0.01", "1.5"], "presence_penalty": ["-1"], "repetition_penalty": ["0", "-1"],
           "frequency_penalty": ["-0.5"], "penalty_last_n": ["-1", "1.5"], "seed": ["0", "-3", "1.5", "true"]}

    def test_group_and_where(self):
        keys = {h: [o["key"] for o in g] for h, g in S.grouped("q4_lite")}
        self.assertEqual(keys["7 Sampling"], list(S.SAMPLING_RULES))
        for o in S.options("q4_lite"):
            if o["group"] == "7 Sampling":
                self.assertEqual((o["where"], o["kind"], S.flag_name(o)), ("sampling", "sampling", "sampling." + o["name"]))
                self.assertIn("http_api.py", o["help"])
                self.assertIn("wins over this", o["help"])
        self.assertIn("thinking 1, non-thinking 0.7", S.option("q4_lite", "temperature")["help"])
        self.assertIn("thinking 0, non-thinking 1.5", S.option("q4_lite", "presence_penalty")["help"])
        for shape in ("hy4", "inkling2"):                         # Qwen4 only
            self.assertFalse(any(o["where"] == "sampling" for o in S.options(shape)))

    def test_every_key_good_and_bad(self):
        self.assertEqual(set(self.GOOD), set(S.SAMPLING_RULES))
        self.assertEqual(set(self.BAD), set(S.SAMPLING_RULES))
        for k, vals in self.GOOD.items():
            for v in vals:
                self.prof(self.gguf, **{k: v})
        for k, vals in self.BAD.items():
            for v in vals:
                with self.assertRaises(S.ShapeProfileError, msg=f"{k}={v}") as e:
                    self.prof(self.gguf, **{k: v})
                self.assertTrue(str(e.exception).startswith(f'"{k}" must be '), str(e.exception))

    def test_blank_writes_nothing(self):
        for base in (self.compact, self.gguf):
            self.assertNotIn("sampling", self.run_cfg(base))
            self.assertNotIn("sampling", self.run_cfg(base, effort="off"))

    def test_values_written_as_numbers(self):
        cfg = self.run_cfg(self.gguf, temperature="0.6", top_p="0.9", top_k="20.0", min_p="0", presence_penalty="1.5",
                           repetition_penalty="1.05", frequency_penalty="0", penalty_last_n="64", seed="7")
        self.assertEqual(cfg["sampling"], {"temperature": 0.6, "top_p": 0.9, "top_k": 20, "min_p": 0.0,
                                           "presence_penalty": 1.5, "repetition_penalty": 1.05,
                                           "frequency_penalty": 0.0, "penalty_last_n": 64, "seed": 7})
        for k in ("top_k", "penalty_last_n", "seed"):
            self.assertIs(type(cfg["sampling"][k]), int)
        self.assertIs(type(cfg["sampling"]["temperature"]), float)
        self.assertEqual(json.loads(json.dumps(cfg))["sampling"], cfg["sampling"])

    def test_merged_with_the_official_block(self):
        d = S._read(self.gguf)
        d["sampling"] = {"experimental_speed_projection": False, "strata_tune": {"pcie_frac": 0.5}, "top_p": 0.7}
        write(self.gguf, d)
        eff = S.effective(self.prof(self.gguf), S._read(self.gguf))
        self.assertEqual(eff["top_p"], ("0.7", "official"))
        self.assertEqual(eff["temperature"], (None, "official"))
        cfg = self.run_cfg(self.gguf, temperature="0.6")
        self.assertEqual(cfg["sampling"], {"experimental_speed_projection": False, "strata_tune": {"pcie_frac": 0.5},
                                           "top_p": 0.7, "temperature": 0.6})
        self.assertEqual(self.run_cfg(self.gguf)["sampling"], d["sampling"])      # nothing yours: the official block as it is
        self.assertEqual(S._read(self.gguf)["sampling"], d["sampling"])           # the official config is not changed

    def test_alias_not_doubled(self):
        d = S._read(self.gguf)
        d["sampling"] = {"repeat_penalty": 1.2, "repeat_last_n": 32, "experimental_speed_projection": False}
        write(self.gguf, d)
        eff = S.effective(self.prof(self.gguf), S._read(self.gguf))        # the alias is shown as the official value
        self.assertEqual((eff["repetition_penalty"][0], eff["penalty_last_n"][0]), ("1.2", "32"))
        self.assertEqual(self.run_cfg(self.gguf)["sampling"], d["sampling"])
        cfg = self.run_cfg(self.gguf, repetition_penalty="1.1", penalty_last_n="64")
        self.assertEqual(cfg["sampling"], {"repetition_penalty": 1.1, "penalty_last_n": 64,
                                           "experimental_speed_projection": False})
        self.assertFalse({"repeat_penalty", "repeat_last_n"} & set(cfg["sampling"]))
        cfg = self.run_cfg(self.gguf, penalty_last_n="16")                 # the other alias stays as it was
        self.assertEqual(cfg["sampling"], {"repeat_penalty": 1.2, "penalty_last_n": 16,
                                           "experimental_speed_projection": False})

    def test_saved_profile_round_trip(self):
        p = self.prof(self.compact, top_k="40", seed="3")
        path = self.tmp / "profiles" / "q.json"
        S.save(path, p)
        self.assertEqual(S.load(path)["values"], {"top_k": "40", "seed": "3"})
        bad = dict(p, values={"top_k": "100"})
        with self.assertRaises(S.ShapeProfileError):
            S.save(path, bad)
        self.assertEqual(S.load(path)["values"], {"top_k": "40", "seed": "3"})


if __name__ == "__main__":
    unittest.main()
