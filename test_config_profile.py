"""A CONFIG row (a Strata run config) becomes a profile: the model's files from the config, the options from the verified profile."""

import unittest
from pathlib import Path

from test_merged_load import tui

import profiles as P
import settings_spec as S


def config_item(**over):
    cfg = {"model_name": "qwen3.8-flash-next-unsloth-ud-iq4_xs-v31", "tokenizer": r"E:\packs\x\tokenizer",
           "args": ["--pack", r"E:\packs\x", "--native", r"E:\m\x-00001-of-00004.gguf", "--expert-profile", r"C:\p.bin",
                    "--max-context", "53728", "--spec", "4", "--mtp", r"E:\mtp\rt", "--vision"],
           "env": {"STRATA_HC_Q8": "1", "STRATA_ROUTE_TAIL_SKIP": "0"},
           "vision": {"mmproj": r"E:\models\mmproj.gguf", "gpu": False, "threads": 6, "max_tokens": 300}}
    cfg.update(over)
    return tui.Item("config", "Qwen3.8-Flash-Next (Unsloth) UD-IQ4_XS-v31  ·  52K", "READY", Path("strata-x.json"), cfg=cfg, family="unsloth")


class ProfileFromConfig(unittest.TestCase):
    def test_model_files_from_the_config_options_from_verified(self):
        v = S.verified()
        prof = tui.profile_from_config(config_item())
        self.assertEqual(prof["name"], "Qwen3.8-Flash-Next (Unsloth) UD-IQ4_XS-v31")
        self.assertEqual(prof["model_name"], "qwen3.8-flash-next-unsloth-ud-iq4_xs-v31")
        self.assertEqual(prof["model"], {"pack": r"E:\packs\x", "native": r"E:\m\x-00001-of-00004.gguf",
                                         "expert_profile": r"C:\p.bin", "tokenizer": r"E:\packs\x\tokenizer"})
        self.assertEqual(prof["vision"]["mmproj"], r"E:\models\mmproj.gguf")
        self.assertEqual(prof["vision"]["mode"], "cpu")
        self.assertEqual(P.without(prof["args"], ["--draft-model"]), P.without(v["args"], ["--draft-model"]))
        self.assertEqual(prof["env"]["STRATA_HC_Q8"], "1")
        self.assertEqual(prof["env"]["STRATA_ROUTE_PRIOR"], v["env"]["STRATA_ROUTE_PRIOR"])
        self.assertNotIn("STRATA_ROUTE_TAIL_SKIP", prof["env"])          # its own option in the settings menu
        self.assertFalse(prof["refusal"]["enabled"])

    def test_without_pictures_the_vision_flag_goes(self):
        prof = tui.profile_from_config(config_item(vision=None))
        self.assertEqual(prof["vision"]["mode"], "off")
        self.assertNotIn("--vision", prof["args"])

    def test_a_config_without_model_files_is_refused(self):
        with self.assertRaises(P.ProfileError):
            tui.profile_from_config(config_item(args=["--max-context", "4096"]))

    def test_new_ids_do_not_collide(self):
        pid = tui.new_profile_id("qwen3.8-flash-next-unsloth-ud-iq4_xs-v31")
        self.assertEqual(pid, "unsloth-ud-iq4_xs-v31")
        P.save(tui.PROFILES_DIR / f"{pid}.json", tui.profile_from_config(config_item()))
        try:
            self.assertEqual(tui.new_profile_id("qwen3.8-flash-next-unsloth-ud-iq4_xs-v31"), pid + "-2")
        finally:
            (tui.PROFILES_DIR / f"{pid}.json").unlink()


class TailSkip(unittest.TestCase):
    def item(self):
        return next(i for i in S.ITEMS if i.key == "route_tail_skip")

    def test_values(self):
        v = S.verified()
        it = self.item()
        self.assertTrue(it.get(v).startswith("default"))
        self.assertEqual(S.apply(it, v, "0")["env"]["STRATA_ROUTE_TAIL_SKIP"], "0")
        self.assertEqual(S.apply(it, v, "7")["env"]["STRATA_ROUTE_TAIL_SKIP"], "7")
        off = S.apply(it, v, "0")
        self.assertNotIn("STRATA_ROUTE_TAIL_SKIP", S.apply(it, off, "default")["env"])
        self.assertEqual(S.changed_items(S.restore(it, off, v), v), [])
        for bad in ("10", "-1", "x"):
            with self.assertRaises(S.Invalid):
                S.apply(it, v, bad)


if __name__ == "__main__":
    unittest.main()
