"""Profiles for Strata's shape engines (Hy4-Flash: component:strata-hy4, Inkling-2-Mini: component:strata-inkling).

These models are not run by Strata's main engine.  The official `strata launch` writes their run config into the
install folder (E:\\strata\\install\\strata-hy4-flash-sq-128.json, strata-inkling-2-mini-sq-20.json, ...), and only the
newer control component (components\\control\\<active>\\serve\\server.py) knows how to start them.

A shape profile is a small file in the TUI's profiles folder that points at one of those official configs ("base") and
keeps only what you changed: context, drafter, port, parallel requests, a few engine options and environment variables.
Starting it writes a run config (the base config with your changes) into the TUI's state folder and runs the active
control component's server.py with it.  The official config itself is never written.
"""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

SCHEMA = "strata-tui.shape-profile/1"
SEED_FILE = "shape-seeded.json"
DSPARK_DEFAULT = r"E:\Model\Inkling-2-Mini-GGUF\dspark-Inkling-2-Mini-Q8_0.gguf"
DFLASH2_DEFAULT = r"E:\Model\models\inkling-2-mini\dflash2.safetensors"

# what each option is and where it goes: "top" = a key of the run config, "arg" = an engine option in "args",
# "env" = an environment variable of the engine, "flag" = a bare engine option (no value) named by the choice
# ("off" = none of them).  "sure": False marks a value whose meaning is only guessed from its
# name (the engine has no help text for it): the settings page says so.
# Inkling-only keys: "custom": (lo, hi) lets a choice also take a typed whole number in that range; "kind": "number"
# is a decimal >= 0; "off_word": that typed word removes the engine option; "pin": the value also goes into the run
# config's "user_args", so the control server treats it as typed by hand (serve/inkling_kind.py engine_args drops a
# --ram-experts-gb 0 and, on two cards, both expert caps unless the person set them); "file": the value is a file
# that must exist; "bool": a "top" choice written as true/false; "group": the heading the settings page shows the
# option under (numbered like the Qwen settings page); "value_unsure": the value that turns it on is not documented.
#: Qwen4's expert profile: 40 layers x 256 experts (control 0.1.75.0 qwen4_family.write_uniform_profile), the most
#: --expert-cache slots there are to fill
Q4_EXPERT_PAIRS = 40 * 256

# ---------------------------------------------------------------------------
# "7 Sampling" (Qwen4): the run config's "sampling" block (where "sampling", kind "sampling"), not an engine option.
# control 0.1.75.0 serve/server.py reads it at start (sampling_defaults_from_config in server_parts/http_api.py, for
# every --engine strata config): it only fills the fields a request leaves out - the request's own value (and Strata's
# Chat settings) win - and a bad value stops the server from starting.  The checks below are that function's, key for
# key; SAMPLING_ALIASES is its alias table (llama.cpp's names for the same two settings: both set = refused to start).
SAMPLING_ALIASES = {"repeat_penalty": "repetition_penalty", "repeat_last_n": "penalty_last_n"}
#: key -> (label, integer?, check, what the check says when it fails)
SAMPLING_RULES = {
    "temperature": ("Temperature", False, lambda x: x >= 0, "a number >= 0 (0 = greedy)"),
    "top_p": ("Top-p", False, lambda x: 0 < x <= 1, "a number with 0 < top_p <= 1"),
    "top_k": ("Top-k", True, lambda x: 1 <= x <= 64, "a whole number 1..64 (the sampled path's limit)"),
    "min_p": ("Min-p", False, lambda x: 0 <= x <= 1, "a number with 0 <= min_p <= 1"),
    "presence_penalty": ("Presence penalty", False, lambda x: x >= 0, "a number >= 0"),
    "repetition_penalty": ("Repeat penalty", False, lambda x: x > 0, "a number > 0 (1 = off)"),
    "frequency_penalty": ("Frequency penalty", False, lambda x: x >= 0, "a number >= 0"),
    "penalty_last_n": ("Penalty window", True, lambda x: x >= 0, "a whole number >= 0"),
    "seed": ("Seed", True, lambda x: x > 0, "a whole number > 0"),
}
#: control 0.1.75.0 serve/qwen4_dialect.py SAMPLING_THINKING / SAMPLING_NON_THINKING (L23-24): what Qwen4 uses when
#: neither the request nor this block sets the field
Q4_SAMPLING_THINKING = {"temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0.0, "presence_penalty": 0.0,
                        "repetition_penalty": 1.0}
Q4_SAMPLING_NON_THINKING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5,
                            "repetition_penalty": 1.0}


def sampling_value(name: str, text: str) -> int | float:
    """The typed value of sampling key `name` as the number written into the "sampling" block (int for a whole-number
    key); ValueError (validate turns it into ShapeProfileError) where http_api.sampling_defaults_from_config would
    refuse it.  Stricter in one place: nan / inf are refused (JSON has no portable spelling for them)."""
    label, whole, ok, want = SAMPLING_RULES[name]
    try:
        x = float(str(text).strip())
    except ValueError:
        raise ValueError(f'"{name}" must be {want}: \'{text}\' is not a number') from None
    if x != x or x in (float("inf"), float("-inf")):
        raise ValueError(f'"{name}" must be {want}: \'{text}\' is not a finite number')
    if whole and x != int(x):
        raise ValueError(f'"{name}" must be {want}: \'{text}\' is not a whole number')
    if not ok(x):
        raise ValueError(f'"{name}" must be {want}')
    return int(x) if whole else x


def _sampling_help(name: str) -> str:
    want = SAMPLING_RULES[name][3]
    alias = next((a for a, c in SAMPLING_ALIASES.items() if c == name), None)
    if name in Q4_SAMPLING_THINKING:
        dflt = (f"Qwen4's own default: thinking {Q4_SAMPLING_THINKING[name]:g}, non-thinking "
                f"{Q4_SAMPLING_NON_THINKING[name]:g} (serve/qwen4_dialect.py)")
    else:
        dflt = "Qwen4 sets none (serve/qwen4_dialect.py): the engine's own default, off"
    return (f"the run config's sampling.{name}: the default for requests that leave {name} out.  {want[0].upper()}"
            f"{want[1:]} (checked as control 0.1.75.0 server_parts/http_api.py sampling_defaults_from_config checks "
            f"it: a bad value stops the server from starting).  "
            + (f"Written as {name}; an official config's {alias} (llama.cpp's name for it) is replaced, not doubled.  "
               if alias else "")
            + f"A request's own value (and Strata's Chat settings) wins over this one.  "
            f"Blank (- back to official) = not written: the official config's value if it has one, else {dflt}")


SAMPLING_OPTIONS = [
    {"key": name, "group": "7 Sampling", "label": label, "where": "sampling", "name": name, "kind": "sampling",
     "sure": True, "help": _sampling_help(name),
     **({"alt_names": [a for a, c in SAMPLING_ALIASES.items() if c == name]}
        if name in SAMPLING_ALIASES.values() else {})}
    for name, (label, _w, _ok, _want) in SAMPLING_RULES.items()
]

SHAPES = {
    "hy4": {
        "title": "Hy4-Flash",
        "exe": "component:strata-hy4",
        "arch": "hy4flash",
        "options": [
            {"key": "context", "label": "Context", "where": "arg", "name": "--max-context", "kind": "choice",
             "choices": ["8192", "32768", "65536", "131072"], "sure": True,
             "help": "how much text it remembers at once (Strata offers 8K to 128K for Hy4)"},
            {"key": "drafting", "label": "Drafter", "where": "top", "name": "drafting", "kind": "choice",
             "choices": ["dfly2", "off"], "sure": True, "help": "DFly2 speculative drafting, or off"},
            {"key": "port", "label": "Port", "where": "top", "name": "port", "kind": "int", "sure": True,
             "help": "the server's port"},
            {"key": "reserve", "label": "HY4_RESERVE_GB", "where": "env", "name": "HY4_RESERVE_GB", "kind": "text",
             "sure": False, "help": "graphics memory kept free, in GB (meaning guessed from the name)"},
            {"key": "cpu_threads", "label": "HY4_CPU_THREADS", "where": "env", "name": "HY4_CPU_THREADS", "kind": "text",
             "sure": False, "help": "processor threads for the experts in RAM (10 measured slower than the default)"},
            {"key": "expert_vram", "label": "HY4_EXPERT_VRAM_GB", "where": "env", "name": "HY4_EXPERT_VRAM_GB",
             "kind": "text", "sure": False, "help": "graphics memory for experts, in GB (meaning guessed from the name)"},
            {"key": "vram_cap", "label": "HY4_VRAM_CAP_GB", "where": "env", "name": "HY4_VRAM_CAP_GB", "kind": "text",
             "sure": False, "help": "upper limit of graphics memory used, in GB (meaning guessed from the name)"},
            {"key": "vcache_frac", "label": "HY4_VCACHE_FRAC", "where": "env", "name": "HY4_VCACHE_FRAC", "kind": "text",
             "sure": False, "help": "share of the expert cache (meaning guessed from the name)"},
            {"key": "vcache_swaps", "label": "HY4_VCACHE_MAX_SWAPS", "where": "env", "name": "HY4_VCACHE_MAX_SWAPS",
             "kind": "text", "sure": False, "help": "expert cache swaps per step (meaning guessed from the name)"},
            {"key": "tail_skip", "label": "STRATA_HY4_TAIL_SKIP", "where": "env", "name": "STRATA_HY4_TAIL_SKIP",
             "kind": "text", "sure": False, "help": "skip the smallest experts (meaning guessed from the name)"},
        ],
    },
    "inkling2": {
        "title": "Inkling-2-Mini",
        "exe": "component:strata-inkling",
        "arch": "inkling2_loop",
        "options": [
            {"key": "context", "group": "1 Context & KV", "label": "Context", "where": "arg", "name": "--max-context", "kind": "choice",
             "choices": ["8192", "32768", "65536", "131072", "262144"], "sure": True, "custom": (4096, 262144),
             "help": "how much text it remembers at once (--max-context N); ←/→ 8K..256K, Enter types your own number"},
            # "draft_arg": the official config may also hold "--draft off" in args, and the control server keeps an explicit
            # --draft over "drafting" (serve/inkling_kind.py engine_args), so run_config sets that arg too (see _apply_drafting)
            {"key": "drafting", "group": "3 Drafting", "label": "Drafter", "where": "top", "name": "drafting", "kind": "choice",
             "choices": ["dspark", "auto", "dflash2", "on", "off"], "sure": True, "draft_arg": "--draft",
             "help": "dflash2: the control server adds --draft dflash2 (+ --draft-beam/--draft-adapt when the engine's "
                     "--info says spec_opts=1) if dflash2.safetensors is beside the model; on: --draft on, loaded even "
                     "where the engine would leave it out (needed for a DFlash2 file elsewhere); auto: the control "
                     "server's measured probe decides; dspark: the old DSpark file below; off: --draft off.  "
                     "--help lists only --draft auto|dspark|off"},
            # "with": passed only while that option has that value; "default": used when neither you nor the official config set it
            {"key": "dspark", "group": "3 Drafting", "label": "DSpark file", "where": "arg", "name": "--dspark", "kind": "text",
             "sure": True, "with": ("drafting", "dspark"), "default": DSPARK_DEFAULT, "file": True,
             "help": "the DSpark drafter file (--dspark PATH), used only while the Drafter is dspark"},
            {"key": "dflash2", "group": "3 Drafting", "label": "DFlash2 file", "where": "env", "name": "STRATA_INK_DFLASH2", "kind": "text",
             "sure": True, "with": ("drafting", ("dflash2", "on")), "default": DFLASH2_DEFAULT, "file": True,
             "help": "the DFlash 2 drafter (STRATA_INK_DFLASH2; not in --help, the engine says \"STRATA_INK_DFLASH2, or "
                     "dflash2.safetensors next to the model\"); a file not beside the model needs Drafter = on"},
            {"key": "draft_beam", "group": "3 Drafting", "label": "Draft beam", "where": "top", "name": "draft_beam", "kind": "int",
             "min": 1, "max": 8, "sure": True, "with": ("drafting", ("dflash2", "auto")),
             "help": "the control server's --draft-beam N (1..8, its default 1); not in --help, added only when the "
                     "control server writes --draft itself (Drafter dflash2/auto) and --info says spec_opts=1"},
            {"key": "draft_adapt", "group": "3 Drafting", "label": "Draft adapt", "where": "top", "name": "draft_adapt", "kind": "choice",
             "choices": ["on", "off"], "bool": True, "sure": True, "with": ("drafting", ("dflash2", "auto")),
             "help": "the control server's --draft-adapt (default on: drafting pauses while it does not pay); not in "
                     "--help, same rule as Draft beam"},
            {"key": "parallel", "group": "6 Server", "label": "Parallel", "where": "top", "name": "parallel", "kind": "choice",
             "choices": ["1", "2", "4", "8"], "sure": True, "custom": (1, 64), "also_arg": "--parallel",
             "help": "requests answered at the same time (--parallel 1..64); Enter types 1..64"},
            {"key": "port", "group": "6 Server", "label": "Port", "where": "top", "name": "port", "kind": "int", "sure": True,
             "help": "the server's port"},
            {"key": "vram_experts", "group": "2 Experts", "label": "VRAM experts GB", "where": "arg", "name": "--vram-experts-gb", "kind": "number",
             "sure": True, "pin": True, "off_word": "off",
             "help": "experts kept in graphics memory, in GiB (--vram-experts-gb F; --help lists it under --bench). "
                     "Strata's fit wrote the start value; type off to leave the option out (engine fills VRAM itself, #6998)"},
            {"key": "ram_experts", "group": "2 Experts", "label": "RAM experts GB", "where": "arg", "name": "--ram-experts-gb", "kind": "number",
             "sure": True, "pin": True, "off_word": "off",
             "help": "experts kept in system memory, in GiB (--ram-experts-gb F; --help lists it under --bench). "
                     "0 = no RAM tier (GPU + SSD only); type off to leave the option out"},
            {"key": "kv", "group": "1 Context & KV", "label": "KV cache", "where": "arg", "name": "--kv", "kind": "choice",
             "choices": ["auto", "fp16", "fp8", "k8v8", "k8v4"], "sure": True,
             "help": "number format of the K/V cache (--kv; smaller formats leave more graphics memory)"},
            {"key": "kv_offload", "group": "1 Context & KV", "label": "KV offload", "where": "arg", "name": "--kv-offload", "kind": "choice",
             "choices": ["auto", "on", "off"], "sure": True, "help": "keep part of the K/V cache in system memory (--kv-offload)"},
            {"key": "vram_reserve", "group": "1 Context & KV", "label": "VRAM reserve MiB", "where": "arg", "name": "--vram-reserve-mib", "kind": "int",
             "min": 0, "sure": True,
             "help": "graphics memory kept free, in MiB (--vram-reserve-mib; --help lists it under --bench, not --serve)"},
            # not in --help.  Sources: control 0.1.70 data/settings-register.json (name STRATA_INK_KV_FIRST: parse "flag",
            # status "opt-in", note "... KV-first placement ... All off by default.") and the 0.1.71 engine's own lines
            # "STRATA_INK_KV_FIRST: %.2f GiB reserved for the K/V of the whole %zu-token context (+ DSpark state and growth
            # margin) before the experts" / "... does not fit next to at least 1.5 GiB of experts on this card; the shipped
            # placement stays".  The value that turns it on is written nowhere found, so no value is offered: you type it.
            {"key": "kv_first", "group": "1 Context & KV", "label": "KV first", "where": "env", "name": "STRATA_INK_KV_FIRST",
             "kind": "text", "sure": True, "value_unsure": True,
             "help": "graphics memory for the K/V of the whole context is reserved before the experts are placed "
                     "(STRATA_INK_KV_FIRST; if that leaves less than 1.5 GiB for experts the engine keeps its own "
                     "placement).  Not in --help; source: control 0.1.70 data/settings-register.json (parse flag, opt-in, "
                     "off by default) and the engine's STRATA_INK_KV_FIRST log lines.  Unset = off"},
            {"key": "cpu_threads", "group": "2 Experts", "label": "CPU threads", "where": "arg", "name": "--cpu-threads", "kind": "int",
             "min": 1, "sure": True,
             "help": "processor threads for the experts in RAM (--cpu-threads; --help lists it under --bench, not --serve)"},
            {"key": "chunk", "group": "2 Experts", "label": "Prefill chunk", "where": "arg", "name": "--chunk", "kind": "int", "min": 1,
             "sure": True, "help": "prompt tokens read per step (--chunk N; not in --help, the engine's log line says "
                                   "\"prefill chunk N (auto ...; --chunk N sets it)\")"},
            {"key": "exact", "group": "2 Experts", "label": "STRATA_INK_EXACT", "where": "env", "name": "STRATA_INK_EXACT", "kind": "choice",
             "choices": ["1", "0"], "sure": True,
             "help": "cold experts: 1 = copied into the card and computed there, 0 = computed on the CPU where they are; "
                     "unset = the engine's launch probe picks (text from the engine, not in --help)"},
            {"key": "turbo", "group": "4 Speed", "label": "Turbo", "where": "flag", "name": "turbo", "kind": "choice",
             "choices": ["off", "turbo", "turbo-max"], "sure": True,
             "help": "router tail skip presets (--turbo | --turbo-max; answers differ slightly; STRATA_INK_TAIL_SKIP, "
                     "if set, wins over it)"},
            # not in --help.  Sources: control 0.1.70 data/settings-register.json note "Opt-in router tail skip (TAILSKIP):
            # off, turbo or turbo-max; --turbo / --turbo-max set it", strata_control/speed_switches.py (choices turbo /
            # turbo-max, off by default) and the 0.1.71 engine's line "[inkling] --%s ignored: STRATA_INK_TAIL_SKIP=%s is
            # set and wins".  The engine also parses its own keys (strings "unknown tail-skip key: ", "rank must be 2..8",
            # "thr must be 0..0.5", "cap must be 0..1") whose written form is documented nowhere found: not offered.
            {"key": "tail_skip", "group": "4 Speed", "label": "Tail skip env", "where": "env", "name": "STRATA_INK_TAIL_SKIP",
             "kind": "choice", "choices": ["off", "turbo", "turbo-max"], "sure": True,
             "help": "the router tail skip as an environment variable (STRATA_INK_TAIL_SKIP=off|turbo|turbo-max); set, it "
                     "wins over Turbo (the engine says \"--turbo ignored: STRATA_INK_TAIL_SKIP=... is set and wins\"), "
                     "off included.  Not in --help; source: control 0.1.70 data/settings-register.json and "
                     "strata_control/speed_switches.py.  Unset = Turbo decides"},
            {"key": "vision", "group": "5 Vision", "label": "Vision file", "where": "arg", "name": "--vision", "kind": "text",
             "sure": True, "off_word": "off", "file": True,
             "help": "the picture reader shard (--vision VISION); type off to start without it"},
            {"key": "vision_reader", "group": "5 Vision", "label": "Vision reader", "where": "arg", "name": "--vision-reader",
             "kind": "choice", "choices": ["auto", "gpu", "cpu"], "sure": True,
             "help": "where pictures are read (--vision-reader auto|gpu|cpu)"},
            {"key": "ep_split", "group": "2 Experts", "label": "IK2_EP_SPLIT", "where": "env", "name": "IK2_EP_SPLIT", "kind": "text",
             "sure": False, "help": "expert split between two cards (only with two GPUs; meaning from the --ep-split option)"},
        ],
    },
    # Qwen4-35B-A3B on the q4_lite shape engine (control 0.1.74.2: strata_control/qwen4_family.py, qwen4_fit.py; the
    # run config keys are what strata_cli/launch/runner.py writes and serve/qwen4_kind.py reads).  Two sources: the
    # .strata builds (Compact / Balanced / Ultra, exe "component:strata-q4-lite/strata-q4-lite", context flag --max-ctx)
    # and Unsloth's GGUF builds (UD-*, exe "component:strata-q4-lite", context flag --max-context).
    # "q4": the option is a Qwen4 run-config key with its own rules (_q4_base_value / _apply_q4), not a plain value.
    # "alt_names": the same engine option under another spelling; the one the official config holds is used.
    # "shown": what the settings page names as the option's flag; "inert": kept in the profile and shown, never written
    # (a strata launch flag that strata launch itself does not use for Qwen4); "blank": unset means nothing written,
    # not a value of 1 (parallel).
    "q4_lite": {
        "title": "Qwen4-35B-A3B",
        "exe": "component:strata-q4-lite",
        "arch": "qwen4exp_q4_lite",
        "name_prefix": "qwen4-35b-a3b-",
        "options": [
            {"key": "context", "group": "1 Context & KV", "label": "Context", "where": "arg", "name": "--max-ctx",
             "alt_names": ["--max-context"], "kind": "choice",
             "choices": ["8192", "32768", "65536", "131072", "262144", "524288", "1048576"], "sure": True,
             "custom": (4096, 1048576),
             "help": "how much text it remembers at once (qwen4_fit.CONTEXTS): the UD GGUF builds 8K..1M (--max-context), "
                     "the .strata builds 8K..512K (--max-ctx; a larger value is lowered to 512K like Strata's "
                     "qwen4_fit.clamp_context).  Strata's default is 128K"},
            {"key": "kv", "group": "1 Context & KV", "label": "KV cache", "where": "arg", "name": "--kv", "kind": "choice",
             "choices": ["int8", "fp16", "k8v4", "fp8", "q4_0"], "sure": True,
             "help": "number format of the K/V cache (qwen4_family.KV_CHOICES, both builds): int8 is Strata's default; "
                     "fp8 is NVIDIA only (KV_BACKENDS); k8v4 / q4_0 leave more memory for long context"},
            {"key": "effort", "group": "2 Thinking", "label": "Effort", "where": "top", "name": "effort", "kind": "choice",
             "choices": ["off", "low", "high", "xhigh"], "sure": True, "q4": True,
             "help": "how hard it thinks before it answers (strata launch --effort; qwen4_family.EFFORTS, default high). "
                     "The run config's \"thinking\" is written beside it (off -> off, else on), as strata launch does. "
                     "A request can still ask for another level (reasoning_effort)"},
            {"key": "loop", "group": "2 Thinking", "label": "Loop (2 steps)", "where": "top", "name": "qwen4_loop",
             "kind": "choice", "choices": ["off", "on"], "sure": True, "q4": True,
             "help": "strata launch --loop: the Loop adapter (Qwen4-35B-A3B-Loop.safetensors beside the model) runs each "
                     "word twice: slower, better answers with less thinking.  Off by default; with it on Strata turns "
                     "the draft layer (MTP) off.  The file must be there (it is downloaded only when Loop is chosen in Strata)"},
            # Qwen4 external drafter (Strata 0.2.29 / control 0.1.77): the run config's top-level "drafting": "dflash2" makes
            # serve/qwen4_kind.py drop --mtp and add the DFlash2 drafter (RadixArk/Qwen4-35B-A3B-Dflash2, downloaded once,
            # `strata launch --drafting dflash2`); "off" = the official config's value (MTP is the draft layer).  Needs an NVIDIA card
            # with compute 7.5+ (the engine's --features dflash2=1; otherwise serve prints a note and keeps MTP); with Loop on
            # serve ignores it.  The drafter file must already be prepared (one launch with --drafting dflash2 does it).
            {"key": "q4_drafter", "group": "3 Drafting", "label": "Drafter (DFlash2)", "where": "top", "name": "drafting",
             "kind": "choice", "choices": ["off", "dflash2"], "sure": True, "q4": True,
             "help": "strata launch --drafting dflash2: an alternative to the draft layer (MTP).  off = MTP (Strata's default); "
                     "dflash2 = the DFlash2 drafter (0.8 GB, downloaded and prepared by the first launch that chooses it); "
                     "serve then does not start the MTP draft layer.  NVIDIA RTX 20 series and newer; elsewhere or with Loop on "
                     "serve keeps MTP and says so.  Strata's own numbers (release 0.2.29): 1.06x to 1.27x on GSQ-RCO IQ2_S, free-form "
                     "chat can be slower on the Compact/Balanced/Ultra builds.  Not measured on this card"},
            {"key": "mtp", "group": "3 Drafting", "label": "MTP draft layer", "where": "top", "name": "qwen4_mtp_mode",
             "kind": "choice", "choices": ["auto", "on", "off"], "sure": True, "q4": True,
             "help": "strata launch --mtp: the model's own draft layer (Qwen4-35B-A3B-MTP.strata for the .strata builds, "
                     "the mtp-rt folder for the GGUF builds).  auto (Strata's default): the engine decides at start; "
                     "on forces it; off starts without it (the run config then names no sidecar)"},
            # The draft layer's window on the UD GGUF builds (control 0.1.75.0): serve/qwen4_kind.extra_args takes --spec and
            # --spec-min-p out of args and, with the MTP on, adds qwen4_family.gguf_spec_args(cfg["qwen4_mtp_spec"]) =
            # "--spec K --spec-min-p 0.5" (an int K; MTP off or Loop on: GGUF_PLAIN_SPEC "--spec 2").  So K is the run
            # config's qwen4_mtp_spec, never an arg.  Engine --help: "--spec N  the MTP drafter's verify window ... up to 8";
            # "--spec %d: a speculative window holds 2..%d tokens".  .strata builds: mtp_engine_args writes STRATA_SPEC_ARGS
            # ("--spec", "2") and ignores the key, so it is refused there (missing()).
            {"key": "spec", "group": "3 Drafting", "label": "MTP window (spec)", "where": "top", "name": "qwen4_mtp_spec",
             "shown": "qwen4_mtp_spec -> --spec K", "kind": "int", "min": 2, "max": 8, "sure": True, "q4": True,
             "help": "how many words the draft layer (MTP) guesses ahead per check: serve starts the UD GGUF builds with "
                     "--spec K --spec-min-p 0.5, K from the run config's qwen4_mtp_spec (setup writes 3: Strata measured "
                     "K=3 on every card it tried, K=4 never clearly better and slower on the 5090, 3080, 3060 and "
                     "5060, qwen4_fit.MTP_SPEC_DEFAULT).  2..8 (the engine's window).  A wider window can be slower: "
                     "each rejected guess is work thrown away (Strata's tuner: windows of 6 or more were 4% to 16% "
                     "slower).  Used only while MTP is auto/on and Loop off (otherwise serve runs --spec 2).  The "
                     ".strata builds run --spec 2 fixed: not written there.  Unset = the official config's value stays"},
            # --spec-min-p: serve/qwen4_kind.extra_args drops any --spec-min-p and writes GGUF_SPEC_MIN_P "0.5" itself; and
            # drafting.apply (run config "drafting": "off") strips it first as an MTP-only flag (drafting.MTP_ONLY_FLAGS).
            # Checked by calling both on a copy of the real run config: the engine always gets 0.5.  "inert": shown, never written.
            {"key": "spec_min_p", "group": "3 Drafting", "label": "MTP min-p", "where": "arg", "name": "--spec-min-p",
             "shown": "--spec-min-p (serve: 0.5)", "kind": "number", "max": 1, "sure": True, "inert": True,
             "help": "engine --spec-min-p P (0..1): how sure the draft layer must be to add one more guess to a window. "
                     "NOT SETTABLE from a run config: Strata's serve takes any --spec-min-p out (drafting.py strips it "
                     "as an MTP-only flag, qwen4_kind.py drops it) and starts the UD GGUF builds with --spec-min-p 0.5 "
                     "(qwen4_family.GGUF_SPEC_MIN_P); the .strata engine ignores it.  Kept in the profile only; "
                     "nothing is written"},
            # --lookup-chain K: not an MTP-only flag for drafting.apply and not touched by qwen4_kind (checked on a copy of the
            # real run config: it reaches the engine).  Not in STRATA_SERVE_FLAGS: the .strata engine would exit 2 -> refused.
            {"key": "lookup_chain", "group": "3 Drafting", "label": "Lookup chain", "where": "arg", "name": "--lookup-chain",
             "kind": "int", "min": 0, "max": 8, "sure": True, "q4": True,
             "help": "engine --lookup-chain K (opt-in, engine default 0 = off): after the draft layer's guesses, up to K "
                     "more guesses copied from text already in the conversation that continues them (the window grows "
                     "to at most 8).  Helps where the answer repeats the prompt (code edits, quotes); it needs the MTP "
                     "on.  Risk: Strata's tuner refuses it because it measured it 3% to 8.5% slower (tune_knobs.py). "
                     "UD GGUF builds only: the .strata engine has no such flag (it would exit 2), nothing is written "
                     "there.  Unset = not written"},
            # --mtp-q4 all|proj|head (engine --help).  drafting.apply strips it ("drafting": "off" -> strip_mtp_flags,
            # MTP_ONLY_FLAGS), checked on a copy of the real run config; and this engine says "--mtp-q4 cannot read a Q8_0
            # projection" while the GGUF builds' mtp-rt is Q8_0 ("draft layer loaded (native Q8_0/Q8_0)"), and head/all
            # "has no effect" without rt/draft_vocab.bin (mtp-rt has none).  "inert": shown, never written.
            {"key": "mtp_q4", "group": "3 Drafting", "label": "MTP 4-bit (mtp-q4)", "where": "arg", "name": "--mtp-q4",
             "shown": "--mtp-q4 (not written)", "kind": "choice", "choices": ["all", "proj", "head"], "sure": True,
             "inert": True,
             "help": "engine --mtp-q4 all|proj|head (opt-in): the draft layer's projections and/or draft head as 4-bit "
                     "copies: less to read per guess, but the guesses can be accepted less often.  NOT SETTABLE here: "
                     "Strata's serve strips it before the start (drafting.py, an MTP-only flag with \"drafting\": "
                     "\"off\"); and on the UD GGUF builds it would not work anyway: their mtp-rt is Q8_0 (the engine: "
                     "\"--mtp-q4 cannot read a Q8_0 projection\") and head/all need rt\\draft_vocab.bin, which mtp-rt "
                     "does not have (\"has no effect\").  The .strata engine has no such flag.  Kept in the profile only; "
                     "nothing is written"},
            # strata launch 0.2.27 --ple q4|q8 (strata_cli/launch/cmd.py:172, settings.PLE_MODES): setup turns it into the
            # --ple-gguf file (qwen4_family.PLE_FILES); here the official config's --ple-gguf is swapped for the other table in
            # the same folder.  The GGUF builds read the table from shard 2 (qwen4_fit.py:30): nothing to swap there.
            {"key": "ple", "group": "4 Memory", "label": "PLE table", "where": "top", "name": "ple", "shown": "--ple-gguf (q4|q8)",
             "kind": "choice", "choices": ["q4", "q8"], "sure": True, "q4": True,
             "help": "strata launch --ple q4|q8: the PLE n-gram table the .strata builds read beside the model, as --ple-gguf "
                     "Qwen4-35B-A3B-PLE-Q4.gguf (11.5 GB) or Qwen4-35B-A3B-PLE-Q8_0.gguf (21.8 GB, more exact).  Strata's "
                     "default is q4, q8 when the RAM holds it (qwen4_fit.ple_for); left unset, the official config's file "
                     "stays.  The other file must be in the same folder (strata launch --ple q4 downloads it).  The UD "
                     "GGUF builds (UD-IQ3_XXS, UD-Q4_K_XL, ...) read the table from their shard 2 (...-00002-of-00002.gguf, "
                     "Strata's setup: \"--ple does not apply\"): a PLE choice is not used there and the profile does not "
                     "start until PLE table is back to official"},
            # strata launch 0.2.27 --tier / --vram-budget-gib (cmd.py:175-178) are Ling-3.2-Air only: for any other model
            # strata launch says "... for Ling-3.2-Air only and ... not used with this model" and writes nothing
            # (settings.py:451-455).  "inert": kept in the profile and shown, never written into the run config.
            {"key": "tier", "group": "4 Memory", "label": "Tier (Ling only)", "where": "top", "name": "tier",
             "shown": "--tier (not used)", "kind": "choice", "choices": ["auto", "A", "B", "C"], "sure": True, "inert": True,
             "help": "strata launch --tier auto|A|B|C (default auto) is for Ling-3.2-Air only: with Qwen4 strata launch "
                     "says it is not used and writes nothing, and the Qwen4 engines have no such option.  Kept in "
                     "the profile only; nothing is written into the run config"},
            {"key": "vram_budget", "group": "4 Memory", "label": "VRAM budget GiB", "where": "top", "name": "vram_budget_gib",
             "shown": "--vram-budget-gib (not used)", "kind": "int", "min": 1, "sure": True, "inert": True,
             "help": "strata launch --vram-budget-gib N (default: what is free) is for Ling-3.2-Air only: with Qwen4 "
                     "strata launch says it is not used and writes nothing.  Kept in the profile only; nothing is "
                     "written into the run config.  Unset = nothing"},
            # the same reserve under the two engines' spellings (control 0.1.74.2 strata_control/qwen4_family.py):
            # the GGUF build's engine takes --vram-reserve-mib (GGUF_RUN_ARGS: "--vram-reserve-mib", "512"); the .strata
            # builds' strata-q4-lite takes --vram-reserve (MB, VRAM_RESERVE_FLAG; STRATA_SERVE_FLAGS has no -mib
            # spelling, and any other flag exits 2).  "name" is the .strata spelling like Context's --max-ctx, so
            # arg_name gives a GGUF build without the option the alt spelling.  Unset = the official config's value stays.
            {"key": "vram_reserve", "group": "4 Memory", "label": "VRAM reserve MiB", "where": "arg", "name": "--vram-reserve",
             "alt_names": ["--vram-reserve-mib"], "shown": "--vram-reserve-mib / --vram-reserve", "kind": "int", "min": 0,
             "sure": True,
             "help": "graphics memory the engine keeps free, in MiB: --vram-reserve-mib N on the UD GGUF builds (setup "
                     "writes 512), --vram-reserve N on the .strata builds (engine default 640; serve adds 1536 on a "
                     "Windows display card unless you set it).  Less reserve leaves more room for the expert cache.  "
                     "Unset = the official config's value stays"},
            # --expert-cache auto|N: the UD GGUF builds' engine flag (control 0.1.75.0 qwen4_family.GGUF_RUN_ARGS writes
            # "--expert-cache", "auto"); auto sizes the cache from the free VRAM at start, so the slot count moves from
            # start to start.  The .strata builds' strata-q4-lite has no such flag (STRATA_SERVE_FLAGS; an unknown flag
            # exits 2): "q4" so _apply_q4 writes it for a GGUF build only.  10240 = the 40 x 256 pairs of the expert profile.
            {"key": "expert_cache", "group": "4 Memory", "label": "Expert cache", "where": "arg", "name": "--expert-cache",
             "kind": "choice", "choices": ["auto"], "custom": (1, Q4_EXPERT_PAIRS), "sure": True, "q4": True,
             "help": "--expert-cache auto|N on the UD GGUF builds: auto (setup writes it) lets the engine size the expert "
                     "cache from the graphics memory free at start, so the slot count changes between starts (the log "
                     "says \"expert cache auto: ... -> N slots\"); a number N (Enter types it, 1..10240, the 40 x 256 "
                     "pairs of the expert profile) is not a slot count: it is a budget of N x the pack's largest expert "
                     "blob, which the engine fills with average-size slots, so the log shows more slots than N (Strata's "
                     "control drafting.py: \"about 1.3 N slots\" on an IQ3_S pack; UD-IQ3_XXS: largest blob 1.70 MB, a "
                     "slot ~1.39 MB, ~1.23 N), and never more than the card holds (4500 here gave 4636, the same count "
                     "auto worked out before its own check).  Unlike auto it is not shrunk after the slots are written, "
                     "so too large a number fills the card: the engine warns \"decode can be several times slower with "
                     "the card this full\".  To aim at S slots type about S / 1.23 and stay a little below what fits.  "
                     "The .strata builds have no such flag: nothing is written there.  Unset = the official config's "
                     "value stays"},
            # strata launch 0.2.27 --vision off|on|gpu|cpu (cmd.py:141, settings.VISION_MODES).  Off takes the picture flags
            # out (runner.py:349-352, 954-961).  The UD GGUF build reads pictures the way setup writes them
            # (setup.py:11520-11567 install_qwen4_gguf, qwen4_family.gguf_engine_args:683-684): a bare --vision in args
            # and the run config's "vision" section (strata-vision.exe of the engine package, mmproj-BF16.gguf beside the
            # model, the CPU reader only); cpu adds both when the official config has none (_apply_q4).  gpu: Qwen4's
            # setup writes no GPU reader, so missing() refuses it; --vision-device is a Ling-3.2 engine option
            # (setup.py:11110) the Qwen4 GGUF engine does not have, and is never written for it.  The .strata builds
            # read no pictures yet (qwen4_family.vision_ready: STRATA_BUILD_FLAG_READY["vision"] False).
            # --conversation-cache-mib / --conversation-cache-slots: the engine's own flags (0.1.77 --help: "RAM budget
            # for parked conversations (default: sized from the free RAM, up to 8192; 0 = off)" and "at most N parked
            # conversations (default 4)").  On a PC with much RAM Strata's serve raises the budget itself
            # (strata_control/conversation_cache_size.py: min(40% of the free RAM above the model and the floor,
            # 25% of the PC's RAM, 128 GiB); on 128 GiB that is 32512 MiB) and writes the flag into the start
            # (serve/server.py conversation_cache_budget_args).  Writing either flag yourself makes serve leave the
            # budget alone (conversation_cache_size.wanted: False when --conversation-cache-mib is in args).  Both are
            # in the GGUF build's start (its engine takes them); the .strata build's strata_engine_args drops any flag
            # outside STRATA_SERVE_FLAGS with one line (qwen4_kind.py: "the engine does not take ..."), so they are
            # written for a GGUF build only, like Expert cache.
            {"key": "conv_cache_mib", "group": "4 Memory", "label": "Conversation cache GiB", "where": "arg",
             "name": "--conversation-cache-mib", "kind": "int", "min": 0, "max": 131072, "sure": True, "q4": True,
             "help": "engine --conversation-cache-mib N: RAM (MiB) the engine keeps for parked conversations (their "
                     "KV, so a long chat does not read its prompt again).  0 = off.  Unset: Strata sizes it from this "
                     "PC's RAM on a PC with much memory (min(40% of the free RAM, 25% of the PC's RAM, 128 GiB); "
                     "32512 MiB on 128 GiB) and the engine alone stops at 8192 MiB.  Setting it yourself stops that "
                     "automatic sizing.  A conversation bigger than the budget spills to the SSD tier "
                     "(E:\\Model\\conversation-spill).  The .strata builds' engine has no such flag: nothing is "
                     "written there.  Unset = the official config's value stays"},
            {"key": "conv_cache_slots", "group": "4 Memory", "label": "Conversation cache slots", "where": "arg",
             "name": "--conversation-cache-slots", "kind": "int", "min": 1, "max": 16, "sure": True, "q4": True,
             "help": "engine --conversation-cache-slots N: at most N conversations parked at once (default 4).  Each "
                     "parked conversation takes part of the Conversation cache GiB budget; with few slots a long chat "
                     "is evicted and spilled to the SSD even when the RAM budget is not full.  Unset = the official "
                     "config's value stays.  The .strata builds' engine has no such flag: nothing is written there"},
            {"key": "vision", "group": "5 Vision", "label": "Pictures", "where": "top", "name": "vision",
             "shown": "--vision + vision section", "kind": "choice", "choices": ["off", "on", "gpu", "cpu"],
             "sure": True, "q4": True,
             "help": "strata launch --vision off|on|gpu|cpu for Qwen4: off takes --vision (and the run config's "
                     "\"vision\" section) out; on keeps what setup wrote; cpu turns pictures on for the UD GGUF builds "
                     "the way Strata's setup does: a bare --vision and a \"vision\" section with strata-vision.exe from "
                     "the q4_lite engine and mmproj-BF16.gguf beside the model, read on the processor.  gpu is not "
                     "offered by Strata's Qwen4 setup (it writes the CPU reader only).  The .strata builds read no "
                     "pictures yet"},
            {"key": "parallel", "group": "6 Server", "label": "Parallel", "where": "top", "name": "parallel", "kind": "int",
             "min": 1, "max": 16, "sure": True, "blank": True,
             "help": "strata launch --parallel N: requests answered at the same time, written as the run config's "
                     "\"parallel\" (serve makes it --batch N).  1..16: the Qwen engine keeps 16 on NVIDIA and AMD "
                     "cards (strata launch: 8 elsewhere).  Unset = not written (Strata's default fits it to the card).  "
                     "Only the UD GGUF builds use it: the .strata builds' engine takes no --batch and ignores it"},
            {"key": "port", "group": "6 Server", "label": "Port", "where": "top", "name": "port", "kind": "int", "sure": True,
             "help": "the server's port"},
            *SAMPLING_OPTIONS,
        ],
    },
}

#: Qwen4 file names and run-config keys (control 0.1.74.2 strata_control/qwen4_family.py: MTP_FILE, GGUF_MTP_RT,
#: LOOP_FILE, MTP_CONFIG_KEY, MTP_MODE_KEY, LOOP_CONFIG_KEY, LOOP_DIRECT_CONFIG_KEY, ALL_LOOP_FLAGS, MAX_CONTEXT_STRATA).
Q4_MTP_FILE = "Qwen4-35B-A3B-MTP.strata"
Q4_GGUF_MTP_RT = "mtp-rt"
Q4_LOOP_FILE = "Qwen4-35B-A3B-Loop.safetensors"
Q4_MTP_KEY = "qwen4_mtp"
Q4_MTP_MODE_KEY = "qwen4_mtp_mode"
Q4_MTP_SPEC_KEY = "qwen4_mtp_spec"      # qwen4_family.MTP_SPEC_CONFIG_KEY: K of the GGUF build's --spec K (an int, default 3)
Q4_LOOP_KEY = "qwen4_loop"
Q4_LOOP_DIRECT_KEY = "loop_direct_t1"
Q4_LOOP_FLAGS = ("--loop-adapter", "--loop-passes", "--loop-coda", "--loop-direct-t1", "--loop", "--loop-file")
Q4_MAX_CONTEXT_STRATA = 524288
#: the PLE tables (control 0.1.74.2 strata_control/qwen4_family.py PLE_FILES; strata launch --ple q4|q8)
Q4_PLE_FILES = {"q4": "Qwen4-35B-A3B-PLE-Q4.gguf", "q8": "Qwen4-35B-A3B-PLE-Q8_0.gguf"}
#: the picture flags strata launch --vision off takes out for Qwen4 (strata_cli/launch/runner.py:349-352)
Q4_VISION_FLAGS = ("--vision", "--vision-device", "--vision-max-pixels")
#: the GGUF build's picture reader as setup writes it (control 0.1.74.2: qwen4_family.GGUF_FILES["mmproj"] (:366),
#: setup.py VEXE (:1008), VISION["cpu"]["max_tokens"] (:1005-1006), VISION_THREADS_CAP and vision_threads (:1757, :1808))
Q4_MMPROJ_FILE = "mmproj-BF16.gguf"
Q4_VISION_EXE = "strata-vision.exe" if os.name == "nt" else "strata-vision"
Q4_VISION_CPU_TOKENS = 300
Q4_VISION_THREADS_CAP = 16
Q4_ENGINE_ID = "strata-q4-lite"


class ShapeProfileError(ValueError):
    pass


# ---------------------------------------------------------------------------
# reading the official configs

def _read(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def shape_of(cfg: dict | None) -> str | None:
    """"hy4" / "inkling2" / "q4_lite" for an official shape-engine run config, else None.  An exe that names a program
    of the component ("component:strata-q4-lite/strata-q4-lite", engine_component.split_reference) is that component."""
    if not isinstance(cfg, dict):
        return None
    exe = str(cfg.get("exe") or "")
    if exe.startswith("component:"):
        exe = exe.partition("/")[0]
    for shape, d in SHAPES.items():
        if exe == d["exe"] or cfg.get("arch") == d["arch"]:
            return shape
    return None


def find_bases(folders) -> list[Path]:
    """The official shape-engine configs (strata-*.json) in these folders, newest first."""
    out, seen = [], set()
    for folder in folders:
        try:
            files = sorted(Path(folder).glob("strata-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        except OSError:
            continue
        for p in files:
            key = str(p).casefold()
            if key in seen:
                continue
            try:
                if shape_of(_read(p)):
                    seen.add(key)
                    out.append(p)
            except (OSError, ValueError):
                pass
    return out


def is_shape_file(path: Path) -> bool:
    """True for a shape profile (so the Qwen profile reader skips it)."""
    try:
        return _read(path).get("schema") == SCHEMA
    except (OSError, ValueError, AttributeError):
        return False


def arg_value(args: list, flag: str) -> str | None:
    args = [str(a) for a in (args or [])]
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args) and not args[i + 1].startswith("--"):
            return args[i + 1]
    return None


def set_arg(args: list, flag: str, value: str | None) -> list[str]:
    """args with flag set to value (replaced in place, or added at the end); value None removes it."""
    out, i, done = [], 0, False
    args = [str(a) for a in (args or [])]
    while i < len(args):
        a = args[i]
        if a == flag:
            has_value = i + 1 < len(args) and not args[i + 1].startswith("--")
            i += 2 if has_value else 1
            if value is not None and not done:
                out += [flag, str(value)]
                done = True
            continue
        out.append(a)
        i += 1
    if value is not None and not done:
        out += [flag, str(value)]
    return out


# ---------------------------------------------------------------------------
# the profile file

def options(shape: str) -> list[dict]:
    return SHAPES[shape]["options"]


def option(shape: str, key: str) -> dict:
    for o in options(shape):
        if o["key"] == key:
            return o
    raise KeyError(key)


def grouped(shape: str) -> list[tuple[str, list[dict]]] | None:
    """[(heading, its options)] in heading order (the numbers in front), each group in table order; None for a shape
    whose options name no group (Hy4: its settings page keeps the plain list)."""
    opts = options(shape)
    if not any(o.get("group") for o in opts):
        return None
    out: dict[str, list[dict]] = {}
    for o in opts:
        out.setdefault(o.get("group") or "9 Other", []).append(o)
    return sorted(out.items(), key=lambda kv: kv[0])


def flag_name(o: dict) -> str:
    """What the option is called where it goes: the engine option, the environment variable or the run config key."""
    if o.get("shown"):
        return o["shown"]
    if o["where"] == "flag":
        return " | ".join("--" + c for c in o["choices"] if c != "off")
    if o["where"] == "top":
        return o["name"] + " (config)"
    if o["where"] == "sampling":
        return "sampling." + o["name"]
    return o["name"]


def default_value(prof: dict, cfg: dict, key: str) -> str | None:
    """The value an option has when your profile does not set it: the official config's, else the option's own
    "default" (a drafter file), else None (the engine's or control server's default)."""
    o = option(prof["shape"], key)
    v = effective(dict(prof, values={}), cfg)[key][0]
    return v if v is not None else o.get("default")


def validate(p) -> None:
    if not isinstance(p, dict):
        raise ShapeProfileError("the profile is not a JSON object")
    if p.get("schema") != SCHEMA:
        raise ShapeProfileError(f'"schema" must be "{SCHEMA}"')
    if p.get("shape") not in SHAPES:
        raise ShapeProfileError(f'"shape" must be one of {", ".join(SHAPES)}')
    if not str(p.get("name") or "").strip():
        raise ShapeProfileError('"name" is empty')
    if not str(p.get("base") or "").strip():
        raise ShapeProfileError('"base" (the official run config) is empty')
    vals = p.get("values", {})
    if not isinstance(vals, dict):
        raise ShapeProfileError('"values" must be an object')
    keys = {o["key"] for o in options(p["shape"])}
    for k, v in vals.items():
        if k not in keys:
            raise ShapeProfileError(f'unknown setting "{k}" for {p["shape"]}')
        if not isinstance(v, str):
            raise ShapeProfileError(f'"{k}" must be text')
        o = option(p["shape"], k)
        off = o.get("off_word") is not None and v == o["off_word"]
        if o["kind"] == "choice" and v not in o["choices"]:
            lo_hi = o.get("custom")
            if not lo_hi:
                raise ShapeProfileError(f'"{k}" must be one of {", ".join(o["choices"])}')
            if not (v.isascii() and v.isdigit() and lo_hi[0] <= int(v) <= lo_hi[1]):
                raise ShapeProfileError(f'"{k}" must be one of {", ".join(o["choices"])} '
                                        f'or a whole number {lo_hi[0]}..{lo_hi[1]}')
        if o["kind"] == "number" and not off:
            try:
                f = float(v)
            except ValueError:
                raise ShapeProfileError(f'"{k}" must be a number' + (f' or {o["off_word"]}' if o.get("off_word") else "")) from None
            if not (f >= 0 and f != float("inf")):
                raise ShapeProfileError(f'"{k}" must be 0 or more')
            if "max" in o and f > o["max"]:
                raise ShapeProfileError(f'"{k}" must be at most {o["max"]}')
        if o["kind"] == "int":
            try:
                n = int(v)
            except ValueError:
                raise ShapeProfileError(f'"{k}" must be a whole number') from None
            if o["key"] == "port" and not 1 <= n <= 65535:
                raise ShapeProfileError('"port" must be 1..65535')
            if "min" in o and n < o["min"]:
                raise ShapeProfileError(f'"{k}" must be at least {o["min"]}')
            if "max" in o and n > o["max"]:
                raise ShapeProfileError(f'"{k}" must be at most {o["max"]}')
        if o["kind"] == "sampling":
            try:
                sampling_value(o["name"], v)
            except ValueError as e:
                raise ShapeProfileError(str(e)) from None
        if o["where"] == "arg" and (not v.strip() or v.startswith("--")):
            raise ShapeProfileError(f'"{k}" is empty or starts with --')
        if o["where"] == "env" and any(c in v for c in "\r\n\0"):
            raise ShapeProfileError(f'"{k}" holds a line break')


def load(path: Path) -> dict:
    p = _read(path)
    validate(p)
    p.setdefault("values", {})
    return p


def save(path: Path, prof: dict) -> None:
    validate(prof)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(prof, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def list_profiles(folder: Path) -> list[tuple[Path, dict | None, str]]:
    out = []
    try:
        files = sorted(Path(folder).glob("*.json"), key=lambda p: p.name.casefold())
    except OSError:
        return []
    for p in files:
        if not is_shape_file(p):
            continue
        try:
            out.append((p, load(p), ""))
        except (OSError, ValueError) as e:
            out.append((p, None, str(e)))
    return out


def title_of(base: Path, cfg: dict) -> str:
    shape = shape_of(cfg)
    name = str(cfg.get("model_name") or Path(base).stem.removeprefix("strata-"))
    prefix = SHAPES[shape].get("name_prefix")
    if prefix and name.casefold().startswith(prefix) and len(name) > len(prefix):
        return f"{SHAPES[shape]['title']} {name[len(prefix):].upper()}"      # qwen4-35b-a3b-ud-iq3_xxs -> UD-IQ3_XXS
    build = name.rsplit("-", 2)
    label = "-".join(build[-2:]).upper() if len(build) >= 3 else name
    return f"{SHAPES[shape]['title']} {label}"


def new_profile(base: Path, cfg: dict) -> dict:
    return {"schema": SCHEMA, "name": title_of(base, cfg), "shape": shape_of(cfg), "base": str(base), "values": {}}


def seed(profiles_dir: Path, state_dir: Path, bases: list[Path]) -> list[Path]:
    """One profile for every official shape config never seen before (a deleted profile is not made again)."""
    record = Path(state_dir) / SEED_FILE
    try:
        seen = set(json.loads(record.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        seen = set()
    have = {str(p.get("base", "")).casefold() for _, p, _ in list_profiles(profiles_dir) if p}
    made = []
    for base in bases:
        key = str(base).casefold()
        if key in seen:
            continue
        seen.add(key)
        if key in have:
            continue
        try:
            cfg = _read(base)
            prof = new_profile(base, cfg)
            stem = Path(base).stem.removeprefix("strata-")
            dest = Path(profiles_dir) / f"{stem}.json"
            n = 2
            while dest.exists():
                dest = Path(profiles_dir) / f"{stem}-{n}.json"
                n += 1
            save(dest, prof)
            made.append(dest)
        except (OSError, ValueError):
            seen.discard(key)
    try:
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text(json.dumps(sorted(seen), indent=1), encoding="utf-8")
    except OSError:
        pass
    return made


# ---------------------------------------------------------------------------
# values: the base config's, with the profile's over them

def arg_name(o: dict, cfg: dict) -> str:
    """The engine option an "arg" option writes: its name, or one of its "alt_names" when that is the spelling the
    official config holds (Qwen4: --max-ctx for a .strata build, --max-context for a GGUF build)."""
    names = [o["name"], *o.get("alt_names", [])]
    args = [str(a) for a in (cfg.get("args") or [])]
    found = next((n for n in names if n in args), None)
    if found:
        return found
    if o.get("alt_names") and not q4_is_strata(cfg):
        return o["alt_names"][0]
    return o["name"]


def q4_model_file(cfg: dict) -> str | None:
    """The model file of a Qwen4 run config: --model (a .strata build) or --native (a GGUF build)."""
    args = cfg.get("args") or []
    return arg_value(args, "--model") or arg_value(args, "--native")


def q4_is_strata(cfg: dict) -> bool:
    return str(q4_model_file(cfg) or "").lower().endswith(".strata")


def _q4_base_value(o: dict, cfg: dict) -> str | None:
    if o["key"] == "effort":
        v = str(cfg.get("effort") or "").lower()
        if v in o["choices"]:
            return v
        t = str(cfg.get("thinking") or "").lower()
        return {"off": "off", "on": "high"}.get(t)
    if o["key"] == "mtp":
        if not cfg.get(Q4_MTP_KEY):
            return "off"
        v = str(cfg.get(Q4_MTP_MODE_KEY) or "auto").lower()
        return v if v in o["choices"] else "auto"
    if o["key"] == "loop":
        return "on" if cfg.get(Q4_LOOP_KEY) else "off"
    if o["key"] == "q4_drafter":
        return "dflash2" if str(cfg.get("drafting") or "").strip().lower() == "dflash2" else "off"
    if o["key"] == "ple":
        name = Path(str(arg_value(cfg.get("args") or [], "--ple-gguf") or "")).name.casefold()
        return next((k for k, f in Q4_PLE_FILES.items() if f.casefold() == name), None)   # a GGUF build's shard 2: None
    if o["key"] == "vision":
        args = [str(a) for a in cfg.get("args") or []]
        if "--vision" not in args:
            return "off"
        dev = arg_value(args, "--vision-device")
        return dev if dev in ("gpu", "cpu") else "on"
    if o["key"] in ("expert_cache", "lookup_chain", "conv_cache_mib", "conv_cache_slots"):
        return arg_value(cfg.get("args") or [], o["name"])
    if o["key"] == "spec":
        v = cfg.get(Q4_MTP_SPEC_KEY)
        return str(v) if isinstance(v, int) and not isinstance(v, bool) else None
    return None


def _drop_args(args: list, flags) -> list[str]:
    """args without these flags, each with its value when it has one (runner.py:349-352)."""
    out, i = [], 0
    args = [str(a) for a in args or []]
    while i < len(args):
        if args[i] in flags:
            i += 2 if i + 1 < len(args) and not args[i + 1].startswith("--") else 1
            continue
        out.append(args[i])
        i += 1
    return out


def q4_ple_path(cfg: dict, ple: str) -> str | None:
    """The --ple-gguf file a .strata build gets for this PLE choice: the official file's folder and the table's name;
    None for a GGUF build (its table is shard 2) or a config without --ple-gguf."""
    cur = arg_value(cfg.get("args") or [], "--ple-gguf")
    if not cur or not q4_is_strata(cfg) or ple not in Q4_PLE_FILES:
        return None
    return str(Path(cur).parent / Q4_PLE_FILES[ple])


def q4_mmproj_path(cfg: dict) -> Path | None:
    """The picture reader file of a GGUF build: mmproj-BF16.gguf in the model's folder (setup.py qwen4_gguf_fetch puts it
    there, beside the --native trunk); None for a .strata build or a config without a model file."""
    model = q4_model_file(cfg)
    if not model or q4_is_strata(cfg):
        return None
    return Path(model).parent / Q4_MMPROJ_FILE


def _version_key(text: str) -> tuple:
    return tuple(int(p) for p in re.findall(r"\d+", text or ""))


def q4_engine_dir(cfg: dict, components: Path | None = None) -> Path | None:
    """The q4_lite engine package (components\\shapes\\q4_lite\\engine\\<package>) the newest by its manifest version, as
    shape_engine.installed(...)[-1]; components comes from the official config's cwd (components\\control\\<ver>) when not given."""
    roots = []
    if components:
        roots.append(Path(components))
    if cfg.get("cwd"):
        roots.append(Path(cfg["cwd"]).parent.parent)
    for comp in roots:
        root = comp / "shapes" / "q4_lite" / "engine"
        found = []
        try:
            folders = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
        except OSError:
            continue
        for d in folders:
            try:
                man = json.loads((d / "engine-component.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(man, dict) and man.get("id") == Q4_ENGINE_ID:
                found.append((_version_key(str(man.get("version") or "")), d.name, d))
        if found:
            return sorted(found)[-1][2]
    return None


def q4_vision_section(cfg: dict, components: Path | None = None) -> dict | None:
    """The run config's "vision" section of a GGUF build with the CPU reader, key for key as setup.py:11565-11567 writes it;
    None when the reader program or the mmproj is not there (setup then leaves pictures off, :11522-11524, :11546-11548)."""
    mmproj = q4_mmproj_path(cfg)
    eng = q4_engine_dir(cfg, components)
    if mmproj is None or eng is None or not mmproj.is_file() or not (eng / Q4_VISION_EXE).is_file():
        return None
    return {"exe": str(eng / Q4_VISION_EXE), "mmproj": str(mmproj), "model": str(q4_model_file(cfg)), "gpu": False,
            "max_tokens": Q4_VISION_CPU_TOKENS, "threads": max(1, min((os.cpu_count() or 8) // 2, Q4_VISION_THREADS_CAP))}


def _insert_bare_vision(args: list) -> list[str]:
    """args with a bare --vision where qwen4_family.gguf_engine_args puts it: after --kv (and the Loop flags), before
    --mtp / --spec; at the end when neither is there."""
    args = [str(a) for a in args or []]
    for flag in ("--mtp", "--spec", "--max-context"):
        if flag in args:
            i = args.index(flag)
            return args[:i] + ["--vision"] + args[i:]
    return args + ["--vision"]


def _q4_find(cfg: dict, name: str) -> str | None:
    """A Qwen4 side file beside the model file (qwen4_family.find_file looks there first), when it exists."""
    model = q4_model_file(cfg)
    if not model:
        return None
    p = Path(model).parent / name
    return str(p) if p.exists() else None


def _apply_q4(prof: dict, base_cfg: dict, cfg: dict, components: Path | None = None) -> None:
    """The profile's Qwen4 choices written the way strata launch writes them (strata_cli/launch/runner.py): effort with
    "thinking" beside it; MTP off = no sidecar key, auto / on = the sidecar path and its mode word; Loop off = no
    qwen4_loop key, no Loop flags in args and no loop_direct_t1, on = the Loop file's path and loop_direct_t1.  The
    context of a .strata build is lowered to 512K (qwen4_fit.clamp_context)."""
    vals = prof.get("values", {})
    effort = vals.get("effort")
    if effort is not None:
        cfg["effort"] = effort
        cfg["thinking"] = "off" if effort == "off" else "on"
    mtp = vals.get("mtp")
    if mtp == "off":
        cfg.pop(Q4_MTP_KEY, None)
        cfg.pop(Q4_MTP_MODE_KEY, None)
    elif mtp in ("auto", "on"):
        if not cfg.get(Q4_MTP_KEY):
            found = _q4_find(base_cfg, Q4_MTP_FILE if q4_is_strata(base_cfg) else Q4_GGUF_MTP_RT)
            if found:
                cfg[Q4_MTP_KEY] = found
        if cfg.get(Q4_MTP_KEY):
            cfg[Q4_MTP_MODE_KEY] = mtp
    drafter = vals.get("q4_drafter")
    if drafter in ("off", "dflash2"):
        cfg["drafting"] = drafter
    loop = vals.get("loop")
    if loop == "off":
        cfg.pop(Q4_LOOP_KEY, None)
        cfg.pop(Q4_LOOP_DIRECT_KEY, None)
        args = [str(a) for a in cfg.get("args") or []]
        for flag in Q4_LOOP_FLAGS:
            args = set_arg(args, flag, None)
        cfg["args"] = args
    elif loop == "on":
        if not cfg.get(Q4_LOOP_KEY):
            found = _q4_find(base_cfg, Q4_LOOP_FILE)
            if found:
                cfg[Q4_LOOP_KEY] = found
        if cfg.get(Q4_LOOP_KEY):
            cfg[Q4_LOOP_DIRECT_KEY] = True
    ple = vals.get("ple")
    if ple is not None:
        path = q4_ple_path(base_cfg, ple)
        if path:
            cfg["args"] = set_arg(cfg.get("args") or [], "--ple-gguf", path)
    expert_cache = vals.get("expert_cache")
    if expert_cache is not None and not q4_is_strata(base_cfg):        # the .strata engine has no --expert-cache (exit 2)
        cfg["args"] = set_arg(cfg.get("args") or [], "--expert-cache", expert_cache)
    for key, flag in (("conv_cache_mib", "--conversation-cache-mib"), ("conv_cache_slots", "--conversation-cache-slots")):
        v = vals.get(key)
        if v is not None and not q4_is_strata(base_cfg):              # the .strata engine has no such flag (dropped with a note)
            cfg["args"] = set_arg(cfg.get("args") or [], flag, v)
    spec = vals.get("spec")
    if spec is not None and not q4_is_strata(base_cfg):                # an int: serve takes K only as an int (qwen4_kind.py)
        cfg[Q4_MTP_SPEC_KEY] = int(spec)
    lookup = vals.get("lookup_chain")
    if lookup is not None and not q4_is_strata(base_cfg):              # not in STRATA_SERVE_FLAGS: the .strata engine exits 2
        cfg["args"] = set_arg(cfg.get("args") or [], "--lookup-chain", lookup)
    vision = vals.get("vision")
    if vision == "off":
        cfg["args"] = _drop_args(cfg.get("args") or [], Q4_VISION_FLAGS)
        cfg.pop("vision", None)            # serve puts --vision back for a "vision" section (server.py:4089-4096)
    elif q4_is_strata(base_cfg):
        if vision in ("gpu", "cpu") and "--vision" in [str(a) for a in cfg.get("args") or []]:
            cfg["args"] = set_arg(cfg.get("args") or [], "--vision-device", vision)       # runner.py:353-354 (serve drops it)
    elif vision == "cpu" and "--vision" not in [str(a) for a in cfg.get("args") or []] and not cfg.get("vision"):
        section = q4_vision_section(base_cfg, components)
        if section is not None:
            cfg["args"] = _insert_bare_vision(cfg.get("args") or [])
            cfg["vision"] = section
    if q4_is_strata(base_cfg):
        args = cfg.get("args") or []
        ctx = arg_value(args, "--max-ctx")
        if ctx and ctx.isdigit() and int(ctx) > Q4_MAX_CONTEXT_STRATA:
            cfg["args"] = set_arg(args, "--max-ctx", str(Q4_MAX_CONTEXT_STRATA))


def base_value(o: dict, cfg: dict) -> str | None:
    if o.get("inert"):
        return None
    if o.get("q4"):
        return _q4_base_value(o, cfg)
    if o["where"] == "arg":
        return arg_value(cfg.get("args") or [], arg_name(o, cfg))
    if o["where"] == "env":
        v = (cfg.get("env") or {}).get(o["name"])
        return None if v is None else str(v)
    if o["where"] == "flag":
        args = [str(a) for a in (cfg.get("args") or [])]
        return next((c for c in o["choices"] if c != "off" and "--" + c in args), None)
    if o["where"] == "sampling":         # the official config's own block, under the name or its alias
        block = cfg.get("sampling") if isinstance(cfg.get("sampling"), dict) else {}
        v = next((block[n] for n in (o["name"], *o.get("alt_names", [])) if block.get(n) is not None), None)
        return None if v is None else str(v)
    v = cfg.get(o["name"])
    if o.get("bool") and isinstance(v, bool):
        return "on" if v else "off"
    if v is None and o["key"] == "drafting":
        return o["choices"][0]
    if v is None and o["key"] == "parallel" and not o.get("blank"):
        return "1"
    if v is None and o["key"] == "port":
        return "8080"
    return None if v is None else str(v)


def effective(prof: dict, cfg: dict) -> dict:
    """{key: (value or None, "profile" | "official" | "default")} for every option of the shape.  "default": an
    option's "default", used only when your profile sets the option it goes "with" and the official config has none."""
    out, vals = {}, prof.get("values", {})
    for o in options(prof["shape"]):
        mine = vals.get(o["key"])
        if mine is not None:
            out[o["key"]] = (mine, "profile")
            continue
        v = base_value(o, cfg)
        if v is None and o.get("default") and o.get("with") and o["with"][0] in vals:
            out[o["key"]] = (o["default"], "default")
        else:
            out[o["key"]] = (v, "official")
    return out


def _wanted(o: dict, eff: dict) -> bool:
    """False for an option tied ("with") to another option's value that is not set."""
    w = o.get("with")
    if not w:
        return True
    want = w[1] if isinstance(w[1], tuple) else (w[1],)
    return eff.get(w[0], (None,))[0] in want


def _apply_drafting(prof: dict, cfg: dict, args: list[str], env: dict | None = None) -> list[str]:
    """The profile's Drafter, also as the engine arg: "off" -> "--draft off"; "on" -> "--draft on" (the engine loads
    DFlash 2 even where it would leave it out); "dspark" / "dflash2" / "auto" -> no --draft, so the control server
    writes it (with --draft-beam / --draft-adapt after its --info probe), and the drafter file (yours, the official
    one or the default) as --dspark / STRATA_INK_DFLASH2 (env, changed in place)."""
    eff = effective(prof, cfg)
    for o in options(prof["shape"]):
        if not o.get("draft_arg") or prof.get("values", {}).get(o["key"]) is None:
            continue
        if eff[o["key"]][0] in ("off", "on"):
            args = set_arg(args, o["draft_arg"], eff[o["key"]][0])
        else:
            args = set_arg(args, o["draft_arg"], None)
    for o in options(prof["shape"]):
        if not o.get("with") or not _wanted(o, eff):
            continue
        v = eff[o["key"]][0]
        if v is None:
            continue
        if o["where"] == "arg" and arg_value(args, o["name"]) is None:
            args = set_arg(args, o["name"], v)
        elif o["where"] == "env" and env is not None and o["name"] not in env:
            env[o["name"]] = v
    return args


def _drop_flag(args: list[str], flag: str) -> list[str]:
    """args without a bare option (one that takes no value)."""
    return [a for a in args if a != flag]


def run_config(prof: dict, base_cfg: dict, *, log_path: Path, control: Path | None) -> dict:
    """The base config with the profile's values applied; args_written follows args, so Strata does not mistake the
    profile's values for options typed by hand."""
    cfg = copy.deepcopy(base_cfg)
    args = list(cfg.get("args") or [])
    env = dict(cfg.get("env") or {})
    eff = effective(prof, base_cfg)
    user = list(cfg.get("user_args") or [])
    for o in options(prof["shape"]):
        v = prof.get("values", {}).get(o["key"])
        if v is None or not _wanted(o, eff) or o.get("q4") or o.get("inert"):
            continue
        off = o.get("off_word") is not None and v == o["off_word"]
        if o["where"] == "arg":
            args = set_arg(args, arg_name(o, base_cfg), None if off else v)
            if o.get("pin"):
                user = set_arg(user, o["name"], None if off else v)
        elif o["where"] == "env":
            env[o["name"]] = v
        elif o["where"] == "flag":
            for c in o["choices"]:
                if c != "off":
                    args = _drop_flag(args, "--" + c)
            if v != "off":
                args.append("--" + v)
        elif o["where"] == "sampling":
            # merged into the block the official config has (experimental_speed_projection, strata_tune, ...): only
            # this key changes; its alias goes, so the engine never sees both (it refuses to start then)
            block = dict(cfg.get("sampling") or {})
            for alt in o.get("alt_names", []):
                block.pop(alt, None)
            block[o["name"]] = sampling_value(o["name"], v)
            cfg["sampling"] = block
        elif o.get("bool"):
            cfg[o["name"]] = v == "on"
        elif o["kind"] == "int" or o["key"] == "parallel":
            cfg[o["name"]] = int(v)
            if o.get("also_arg") and arg_value(args, o["also_arg"]) is not None:
                args = set_arg(args, o["also_arg"], v)     # the control server keeps an explicit --parallel over "parallel"
        else:
            cfg[o["name"]] = v
    args = _apply_drafting(prof, base_cfg, args, env)
    if user:
        cfg["user_args"] = user
    elif "user_args" in cfg:
        cfg.pop("user_args")
    cfg["args"] = args
    if prof["shape"] == "q4_lite":
        _apply_q4(prof, base_cfg, cfg, control.parent.parent if control is not None else None)
    if "args_written" in cfg:
        cfg["args_written"] = list(cfg["args"])
    if env:
        cfg["env"] = env
    cfg["log"] = str(log_path)
    if control is not None:
        cfg["cwd"] = str(control)
    return cfg


def port_of(prof: dict, cfg: dict) -> int:
    v = effective(prof, cfg)["port"][0]
    try:
        return int(v)
    except (TypeError, ValueError):
        return 8080


# ---------------------------------------------------------------------------
# where it runs: the ACTIVE control component (an update moves it; the base config's own "cwd" can be stale)

def control_dir(base_cfg: dict, components: Path | None = None) -> Path | None:
    roots = []
    cwd = base_cfg.get("cwd")
    if cwd:
        roots.append(Path(cwd).parent)                       # ...\components\control\<ver> -> ...\components\control
    if components:
        roots.append(Path(components) / "control")
    for root in roots:
        try:
            active = json.loads((root / "active.json").read_text(encoding="utf-8"))
            folder = root / str(active.get("folder") or active.get("version") or "")
            if (folder / "serve" / "server.py").is_file():
                return folder
        except (OSError, ValueError, AttributeError):
            pass
    if cwd and (Path(cwd) / "serve" / "server.py").is_file():
        return Path(cwd)
    return None


def control_python(control: Path) -> Path:
    win = control / "python" / "python.exe"
    if win.is_file() or os.name == "nt":
        return win
    return control / "python" / "bin" / "python3"


def launch_command(control: Path, run_path: Path, port: int) -> list[str]:
    return [str(control_python(control)), str(control / "serve" / "server.py"),
            "--engine", "strata", "--config", str(run_path), "--port", str(port)]


def missing(prof: dict, components: Path | None = None) -> list[str]:
    base = Path(prof["base"])
    if not base.is_file():
        return [f"the official config is gone: {base}"]
    try:
        cfg = _read(base)
    except (OSError, ValueError) as e:
        return [f"the official config cannot be read: {e}"]
    out = []
    eff = effective(prof, cfg)
    mine = {o["name"] for o in options(prof["shape"]) if o.get("file") and eff[o["key"]][1] == "profile"}
    # Qwen4: the files of the run config (Pictures off takes --vision out; a PLE choice swaps --ple-gguf)
    run = run_config(prof, cfg, log_path=Path("unused.log"), control=None) if prof["shape"] == "q4_lite" else None
    files_args = (run if run is not None else cfg).get("args") or []
    for flag in ("--native", "--engram", "--vision"):
        f = arg_value(files_args, flag)
        if f and flag not in mine and not Path(f).is_file():
            out.append(f"{flag} file missing: {f}")
    for o in options(prof["shape"]):
        # a drafter file is checked while its Drafter is chosen; another file only when it is yours (the official
        # --vision is checked above)
        if o.get("file") and _wanted(o, eff) and ("with" in o or eff[o["key"]][1] == "profile"):
            f = eff[o["key"]][0]
            if f and f != o.get("off_word") and not Path(f).is_file():
                out.append(f"{o['name']} file missing: {f}")
    if prof["shape"] == "q4_lite":
        ple = eff["ple"][0] if eff["ple"][1] == "profile" and q4_ple_path(cfg, eff["ple"][0]) else None   # GGUF: shard 2
        for flag in ("--model", "--ple-gguf"):
            f = arg_value(files_args, flag)
            if f and not Path(f).is_file():
                if flag == "--ple-gguf" and ple:
                    other = "q8" if ple == "q4" else "q4"
                    out.append(f"PLE table {ple} missing: {f} (strata launch --ple {ple} downloads it; or set PLE "
                               f"table to {other} / back to official)")
                else:
                    out.append(f"{flag} file missing: {f}")
        vision = eff["vision"][0] if eff["vision"][1] == "profile" else None
        has_vision = "--vision" in [str(a) for a in cfg.get("args") or []] or isinstance(cfg.get("vision"), dict)
        if vision in ("on", "gpu", "cpu") and q4_is_strata(cfg):
            out.append(f"Pictures {vision}: the .strata builds of Qwen4 read no pictures yet (Strata's control "
                       f"qwen4_family.vision_ready is False for them); the UD GGUF builds can (Pictures cpu).  Set "
                       f"Pictures to off or back to official")
        elif vision == "gpu":
            out.append("Pictures gpu: Strata's Qwen4 setup writes only the CPU picture reader (setup.py "
                       "install_qwen4_gguf: vision gpu false), so the graphics card is not offered; set Pictures to cpu")
        elif vision == "on" and not has_vision:
            out.append("Pictures on keeps what setup wrote, and the official config has no picture reader; set Pictures "
                       "to cpu to add it")
        elif vision == "cpu" and not has_vision:
            mmproj, eng = q4_mmproj_path(cfg), q4_engine_dir(cfg, components)
            if mmproj is not None and not mmproj.is_file():
                out.append(f"Pictures cpu: picture reader file missing: {mmproj} ({Q4_MMPROJ_FILE}, the file Strata's "
                           f"setup downloads for pictures); put it there or set Pictures to off")
            if eng is None:
                out.append("Pictures cpu: no q4_lite engine package found (components\shapes\q4_lite\engine)")
            elif not (eng / Q4_VISION_EXE).is_file():
                out.append(f"Pictures cpu: picture reader program missing: {eng / Q4_VISION_EXE}")
        # a GGUF build reads the table from the --ple-gguf shard setup wrote (control 0.1.75.0 setup.py install_qwen4_gguf:
        # "--ple does not apply to {model}: its second file holds the PLE table"), so a PLE choice changes nothing there:
        # said here instead of being kept silently (the way Expert cache on a .strata build is)
        if eff["ple"][1] == "profile" and not q4_is_strata(cfg):
            shard = Path(str(arg_value(cfg.get("args") or [], "--ple-gguf") or "")).name or "its second file"
            out.append(f"PLE table {eff['ple'][0]}: does not apply to the UD GGUF builds: they read the table from "
                       f"{shard} (Strata's setup: \"--ple does not apply ... its second file holds the PLE table\"), so "
                       f"nothing is written; set PLE table back to official")
        if q4_is_strata(cfg):
            if eff["spec"][1] == "profile":
                out.append(f"MTP window (spec) {eff['spec'][0]}: the .strata builds' draft layer runs --spec 2 fixed "
                           f"(Strata's qwen4_family.STRATA_SPEC_ARGS), so nothing is written; set it back to official")
            if eff["lookup_chain"][1] == "profile":
                out.append(f"Lookup chain {eff['lookup_chain'][0]}: the .strata builds' engine has no --lookup-chain (it "
                           f"would exit 2), so nothing is written; set Lookup chain back to official")
        if eff["expert_cache"][1] == "profile" and q4_is_strata(cfg):
            out.append(f"Expert cache {eff['expert_cache'][0]}: the .strata builds' engine has no --expert-cache (it "
                       f"would exit 2), so nothing is written; set Expert cache back to official")
        vis = run.get("vision")
        if isinstance(vis, dict):
            for key in ("exe", "mmproj"):
                if vis.get(key) and not Path(str(vis[key])).is_file():
                    out.append(f"vision {key} missing: {vis[key]}")
        if eff["mtp"][0] in ("auto", "on"):
            if not run.get(Q4_MTP_KEY):
                out.append(f"MTP draft layer not found beside the model ({Q4_MTP_FILE if q4_is_strata(cfg) else Q4_GGUF_MTP_RT}); "
                           f"set MTP to off")
            elif not Path(run[Q4_MTP_KEY]).exists():
                out.append(f"{Q4_MTP_KEY} missing: {run[Q4_MTP_KEY]}")
        if eff["loop"][0] == "on":
            if not run.get(Q4_LOOP_KEY):
                out.append(f"Loop file not found beside the model ({Q4_LOOP_FILE}); choose Loop in Strata once to "
                           f"download it, or set Loop to off")
            elif not Path(run[Q4_LOOP_KEY]).is_file():
                out.append(f"{Q4_LOOP_KEY} missing: {run[Q4_LOOP_KEY]}")
    tok = cfg.get("tokenizer")
    if tok and not Path(tok).is_dir():
        out.append(f"tokenizer folder missing: {tok}")
    control = control_dir(cfg, components)
    if control is None:
        out.append("no control component with serve/server.py found (components\\control\\active.json)")
    elif not control_python(control).is_file():
        out.append(f"the control component's python is missing: {control_python(control)}")
    return out
