"""The environment Strata itself would give the engine, and what this TUI's profile changes in it.

Strata's own rule has two parts; this module reads both from the installed files and recomputes them here.  setup.py is
never run and its logic is never imported - only the numbers of its MODELS table are read, through the ``strata_setup``
module STRATA-TUI.py already put on sys.path.

The parts of the official environment, in the order they are applied:

1. the ``"env"`` of Strata's own run config for this model (``<STRATA_ROOT>/strata-<model>.json``), which setup wrote at
   install time.  Which file belongs to a profile is told by the ``--pack`` both of them carry (a profile is a copy of a
   config's settings), and as a second attempt by the config's ``model_name``.
2. the rules ``setup.py`` applies when it writes that file, which came after it and win over it:
     setup.py:4465-4483  ``unsloth_default_env()`` of the installed Strata (STRATA_ROOT, ``git describe``
                         v0.2.13.1-138-g9f6b808a): the environment setup writes for Unsloth's files only -
                         ``family != "unsloth"`` returns an empty dict, so GSQ-RCO's IQ3_S and every other non-Unsloth
                         pack get nothing added.
     setup.py:4478-4479 ``STRATA_MMQ_KQ=1`` for UD-Q5_K_XL and UD-Q6_K_XL, and nothing for UD-Q4_K_XL.
     setup.py:4469-4470  ``STRATA_HC_Q8`` is written by NOBODY any more: those lines say it is the engine's own default
                         now, and the engine turns it on when the GGUF ships its hyper-connection projections as Q8_0
                         (src/program/generate.cpp:4445-4450 asks the environment only when nothing was set, and
                         src/core/native_dense.cpp:578-585 reads the shards for that answer; the name rule is
                         native_dense.cpp:91-98, the ``_inject`` rows are excluded and the type check is
                         ``type == 8`` = Q8_0).  An older setup (components/control/0.1.58/setup.py:4361-4381) wrote
                         ``STRATA_HC_Q8=1`` for the very same files, which is why a config made with it still carries
                         the line: such a file is left as it is, and the engine enables it either way.
     setup.py:4480-4482 ``STRATA_ROUTE_TAIL_SKIP=0`` outside the RAM-budget mode, and not on Linux with a gfx1200 /
                         gfx1201 card (there the engine's rank 7 stays).
     setup.py:3817-3822  ``unsloth_budget()`` says when the RAM-budget mode applies: ``--resident-budget-gib`` asked
                         for, a unified-memory APU, or the experts with UNSLOTH_RESIDENT_BESIDE_GB (setup.py:3814)
                         beside them not fitting the PC's RAM.  Here ``asked`` is the ``--resident-budget-gib`` of the
                         official config's own engine command, because that is the mode that config was written with;
                         the unified-memory answer is read from the config the same way Strata's server reads it
                         (serve/server.py:3873-3879), and the RAM is measured from the live computer.  When neither
                         the numbers of the installed setup nor the live RAM can answer, the tail skip is left
                         unwritten and the answer's "why" says so: a value setup would not have written is never guessed.

On top of that comes the profile's own ``"env"``: the TUI starts the engine with ``STRATA_NO_PRESET=1``, so Strata does
not merge its own preset, and the run config the TUI writes is the last word (serve/server.py:4434-4435 applies that
file's ``env`` over the inherited environment).  A value in the profile therefore always wins, and a variable the
profile does not name is left as the official layer has it.

Finally the engine's settings register (``<STRATA_ROOT>/data/settings-register.json``, scanned from the engine's code):
a name there with ``"status": "retired"`` is a variable the engine does not read any more, so setting one is worth a
word.  Nothing is removed by itself: the profile is yours, and an older Strata might still read the line.

Nothing in this module writes anywhere.  The merged environment only lands in the run config STRATA-TUI.py writes for a
start (profiles.run_config with ``official_env``), never into a profile file.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
from pathlib import Path
from typing import Any
import manager_config

#: the variables the settings menu has a three-way switch for: on, off, or follow official (write nothing there)
TAIL_SKIP = "STRATA_ROUTE_TAIL_SKIP"
HC_Q8 = "STRATA_HC_Q8"

#: what each value of the merged environment came from, as the settings menu shows it
SOURCES = {"profile": "profile (yours)", "official": "official (Strata's own)"}


# --------------------------------------------------------------------------- reading the installed files, once

_CACHE: dict[Path, tuple] = {}      # file -> (its stamp, the parsed content)


def _read(path: Path) -> dict | None:
    """A JSON file as a dict, the UTF-8 BOM Strata writes accepted; None when it cannot be read or is not an object."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _cached_read(path: Path) -> dict | None:
    """_read with the answer kept while the file is the same one (size and modified time): the main menu refreshes its
    status line every second, and settings-register.json is a megabyte of JSON."""
    path = Path(path)
    try:
        st = path.stat()
        stamp = (st.st_size, st.st_mtime_ns)
    except OSError:
        return None
    hit = _CACHE.get(path)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    value = _read(path)
    _CACHE[path] = (stamp, value)
    return value


def _flag(argv: Any, flag: str) -> str | None:
    """The last value of a one-value flag of an engine command (Strata's own user_args shape: a plain list)."""
    args = [str(x) for x in (argv or [])]
    value = None
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            value = args[i + 1]
    return value


def _same_path(value: Any) -> str:
    """A path in the shape a comparison uses: no case, no slashes, nothing at the end."""
    return str(value or "").strip().strip('"').replace("\\", "/").rstrip("/").casefold()


def _env_of(cfg: dict) -> dict[str, str]:
    """The ``"env"`` of a run config, in the shape the engine wants it (every value text there)."""
    env = (cfg or {}).get("env") or {}
    return {str(k): str(v) for k, v in env.items()} if isinstance(env, dict) else {}


# --------------------------------------------------------------- Strata's own run config for this profile

def config_for(profile: dict, strata_root: Path | str) -> tuple[Path | None, dict]:
    """(the run config file Strata wrote for this model, its content) or (None, {}) when it has none.

    Matched by the ``--pack`` both carry (a profile came from that config's settings, and keeps its pack), and by
    ``model_name`` when the pack names nothing."""
    pack = _same_path((profile.get("model") or {}).get("pack"))
    name = str(profile.get("model_name") or "").strip()
    by_pack = by_name = None
    for path in sorted(Path(strata_root).glob("strata-*.json"), key=lambda p: p.name.casefold()):
        cfg = _cached_read(path)
        if not cfg:
            continue
        if not by_pack and pack and _same_path(_flag(cfg.get("args"), "--pack")) == pack:
            by_pack = (path, cfg)
        elif not by_name and name and str(cfg.get("model_name") or "").strip() == name:
            by_name = (path, cfg)
    return by_pack or by_name or (None, {})


# -------------------------------- what setup.py writes for a model, recomputed with the numbers of the installed one

def _setup():
    """The setup.py of the Strata ROOT that STRATA-TUI.py imported (never run: the module is only read).  None when that
    module is not on the way: the answer of the rules that need its numbers is then "cannot be told"."""
    import sys
    import importlib
    for name in ("setup", "strata_setup"):                     # the names it is known by here and in the tests
        mod = sys.modules.get(name)
        if mod is not None and hasattr(mod, "MODELS"):
            return mod
    try:
        mod = importlib.import_module("setup")                 # the ROOT on sys.path, as STRATA-TUI.py has it
        return mod if hasattr(mod, "MODELS") else None
    except Exception:                                          # noqa: BLE001 - nothing on the path to read
        return None


def _models(model: str | None) -> dict:
    """One row of setup's MODELS table (its numbers are read, never a rule run): {} when nothing can be read."""
    table = getattr(_setup(), "MODELS", {})
    row = table.get(model) if isinstance(table, dict) else None
    return row if isinstance(row, dict) else {}


def _resident_beside() -> float:
    """setup.py:3814 UNSLOTH_RESIDENT_BESIDE_GB, read from the installed setup instead of copied."""
    try:
        return float(getattr(_setup(), "UNSLOTH_RESIDENT_BESIDE_GB", 16))
    except Exception:                                          # noqa: BLE001 - nothing to read
        return 16.0


class MEMORYSTATUSEX(ctypes.Structure):
    """MEMORYSTATUSEX of Windows' kernel32, in the size the function wants (dwLength is the size of this struct)."""
    _fields_ = [("dwLength", ctypes.c_uint32), ("dwMemoryLoad", ctypes.c_uint32),
                ("ullTotalPhys", ctypes.c_uint64), ("ullAvailPhys", ctypes.c_uint64),
                ("ullTotalPageFile", ctypes.c_uint64), ("ullAvailPageFile", ctypes.c_uint64),
                ("ullTotalVirtual", ctypes.c_uint64), ("ullAvailVirtual", ctypes.c_uint64),
                ("ullAvailExtendedVirtual", ctypes.c_uint64)]


def live_ram_gib() -> float | None:
    """This computer's RAM, in GiB, from the live Windows counter (GlobalMemoryStatusEx); None when it cannot tell."""
    try:
        ms = MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)) == 0:
            return None
        return ms.ullTotalPhys / 2 ** 30
    except Exception:                                          # noqa: BLE001 - no counter, no answer, no guess
        return None


def uma_from_config(cfg: dict) -> bool:
    """The unified-memory answer of a run config, told as Strata's own server tells it (serve/server.py:3873-3879: the
    list under "gpus" only counts when the config names "gpus_asked"). False when the config does not say."""
    gpus = (cfg or {}).get("gpus")
    if not (cfg or {}).get("gpus_asked") or not isinstance(gpus, list):
        return False
    return any(isinstance(g, dict) and g.get("uma") for g in gpus)


def _budget(cfg: dict, model: str | None, *, ram: float | None = None) -> tuple[bool | None, str]:
    """(the RAM-budget mode of setup.py:3817-3822 for this official config - or None when nothing can be told about it,
    and the words that say which of the three answers it is and from what numbers).

    ``asked`` is the mode setup was asked for: it stands in the engine command of the config that was written with it,
    so this cannot disagree with the file the rules are applied to. A profile's own ``--resident-budget-gib`` is not
    asked twice - a profile is a copy of a config's settings, and its environment is written for that mode."""
    row = _models(model)
    if not row:
        return None, f"the installed setup names no row of {model} of its own"
    if not row.get("budget"):
        return False, (f"{model} is not a model of the RAM budget mode in the installed setup (its row says so: "
                       "setup.py:3817)")
    if _flag((cfg or {}).get("args"), "--resident-budget-gib") is not None:
        return True, (f"{model} is asked for with a --resident-budget-gib of its official config: setup is asked "
                      "for the RAM budget mode (setup.py:3817)")
    if uma_from_config(cfg):
        return True, (f"{model} keeps the RAM budget mode: the official config says a card of unified memory of its "
                      "GPUs (setup.py:3817, #1715)")
    if ram is None:
        ram = live_ram_gib()
    arena = float(row.get("arena_gb") or 0)
    if ram is None or not arena:
        return None, (f"the RAM of this computer or the arena of {model} is not to read here "
                      "(setup.py:3818 compares those two numbers)")
    need = arena / 1.073741824 + _resident_beside()
    if ram < need:
        return True, (f"the experts of it ({row['arena_gb']} GiB of arena) do not fit beside the "
                      f"{_resident_beside()} GiB that stays in RAM of the {round(ram, 1)} GiB this computer has "
                      f"({round(need, 1)} GiB would be wanted), so setup.py:3822 keeps this model in the RAM budget "
                      "mode")
    return False, (f"every expert of it fits in the RAM this computer has ({row['arena_gb']} GiB of arena, beside the "
                   f"{_resident_beside()} GiB of the {round(ram, 1)} GiB RAM, {round(need, 1)} GiB wanted)")


def in_budget_mode(cfg: dict, model: str | None, *, ram: float | None = None) -> bool | None:
    """The RAM-budget mode of setup.py:3817-3822 for this official config, or None when nothing can be told about it
    (no row of the model in the installed setup, and no RAM and no arena to compare): guessing would write a value that
    setup itself would not write."""
    return _budget(cfg, model, ram=ram)[0]


def engine_is_hip(strata_root: Path | str) -> bool:
    """Is the engine this TUI starts an AMD one: its folder says in its name (the installed one reads
    0.1.59-windows-x86_64-cuda-cuda13). Strata's server reads the same word from the exe it runs (serve/server.py:3386)."""
    import profiles as P                                       # circular-free: profiles does not import this module
    folder = P.active_engine_folder(Path(strata_root) / "components")
    name = (folder.name if folder else "").lower()
    return any(word in name for word in ("hip", "rocm", "amdgpu"))


def setup_rules(family: str | None, model: str | None, cfg: dict, *, ram: float | None = None,
                hip: bool = False, arch: str | None = None, win: bool | None = None) -> tuple[dict[str, str], str]:
    """(the variables setup.py:4465-4483 adds for this model, why only these and no more).

    `hip`, `arch` and `win` are what setup's own call gives unsloth_default_env: an AMD engine, the gfx of its card,
    and the platform (setup's WIN, setup.py:93, whose answer this computer's os.name gives when nothing is said).  On
    Windows the gfx12 exception of setup.py:4480 cannot apply at all; on another system and an AMD engine without
    `arch` the answer is not to write a 0 at all, because on a gfx12 card that value would turn off a skip that pays
    there, and which card it is cannot be read from here."""
    if not family or not model:
        return {}, "family and model unknown: the profile matches no installed Strata config that setup can name"
    if family != "unsloth":
        return {}, f"not an Unsloth file (family {family}): Strata writes no environment for those (setup.py:4476-4477)"
    env: dict[str, str] = {}
    if model in ("UD-Q5_K_XL", "UD-Q6_K_XL"):                  # setup.py:4478-4479
        env["STRATA_MMQ_KQ"] = "1"
    if win is None:
        win = os.name == "nt"                                            # setup.py:93, from this computer
    if not win and hip and arch is None:
        return env, (f"the Unsloth rules for {model}, except the tail skip: this is no Windows and an AMD engine, "
                     "and the gfx of the card is not known here, where setup.py:4480 looks at it")
    gfx12_linux = bool(hip) and not win and str(arch or "").lower().startswith(("gfx1200", "gfx1201"))
    in_budget, words = _budget(cfg, model, ram=ram)
    if in_budget is None:
        return env, (f"the Unsloth rules for {model}, except the tail skip: whether this model is inside the RAM "
                     f"budget cannot be told: {words}")
    if in_budget:
        return env, (f"the Unsloth rules for {model}, except the tail skip: {words}, where setup.py:4480 keeps the "
                     "engine's own rank")
    if not gfx12_linux:
        env[TAIL_SKIP] = "0"                                    # setup.py:4480-4482
        return env, (f"the Unsloth rules for {model}: {TAIL_SKIP}=0 was written because {words}, where the skip of "
                     "the missed tail experts costs KL (setup.py:4465,4480-4482)")
    return env, (f"the Unsloth rules for {model}, except the tail skip: this engine runs on a gfx12 card, where "
                 "setup.py:4480 keeps the skip of the missed tail experts on")


# --------------------------------------------------- the Q8_0 hyper-connection projections of the model's own GGUF

_HC_SUFFIXES = (".hc_attn_down.weight", ".hc_attn_up.weight", ".hc_attn_inject.weight",
                ".hc_ffn_down.weight", ".hc_ffn_up.weight", ".hc_ffn_inject.weight")
_SHARD = re.compile(r"-\d{5}-of-\d{5}\.gguf$", re.I)


def gguf_shards(profile: dict) -> list[Path]:
    """The GGUF files of a profile: ``model.native`` with its shards, and ``model.ple_gguf``.

    The shards are named by Strata (``name-00001-of-00004.gguf``) and every one of them must be read: a shard of no
    tensors of its own (Unsloth v3.1's first one) carries only a header, and the hyper-connection projections of these
    models are in the later shards."""
    model = profile.get("model") or {}
    native, ple = model.get("native"), model.get("ple_gguf")
    out: list[Path] = []
    if native:
        path = Path(str(native))
        out.append(path)
        if _SHARD.search(path.name):
            prefix = _SHARD.sub("", path.name)                 # everything before "-00001-of-00004"
            pattern = re.compile(rf"{re.escape(prefix)}-\d{{5}}-of-\d{{5}}{re.escape(path.suffix)}", re.I)
            out += [p for p in path.parent.glob(prefix + "-*.gguf") if pattern.fullmatch(p.name) and p != path]
    if ple and str(ple).lower().endswith(".gguf"):
        out.append(Path(str(ple)))
    seen, only = set(), []
    for p in out:                                             # the first shard is in the list once already
        if p not in seen and p.is_file():
            seen.add(p)
            only.append(p)
    return sorted(only, key=lambda p: p.name)


def _hc_q8_name(name: str) -> bool:
    """native_dense.cpp:91-98 hc_q8_name: the block rows by their suffix, and S25's final mixer too."""
    return name in ("output_hc_down.weight", "output_hc_up.weight") or (
        name.startswith("blk.") and name.endswith(_HC_SUFFIXES))


_Q8_HC: dict[tuple, bool] = {}


def gguf_carries_q8_hc(paths: list[Path]) -> bool | None:
    """Do these files ship their hyper-connection projections as Q8_0, as native_dense.cpp:578-585 reads them (type 8 =
    Q8_0, two dimensions, the ``_inject`` rows left out)? None when no file could be read.  The answer is kept while
    the files of the question are the same ones, because a 47 GB shard holds more than its header."""
    stamp = []
    for path in paths:
        try:
            st = path.stat()
            stamp.append((str(path), st.st_size, st.st_mtime_ns))
        except OSError:
            return None
    if not stamp:
        return None
    key = tuple(stamp)
    if key in _Q8_HC:
        return _Q8_HC[key]
    try:
        from gguf_reader import GGUFFile                       # ROOT/tools, as STRATA-TUI.py imports it
    except Exception:                                          # noqa: BLE001 - no Strata reader here
        return None
    value, read = False, False
    for path in paths:
        try:
            tensors = GGUFFile(path).tensors
        except Exception:                                       # noqa: BLE001 - this file tells nothing
            continue
        read = True
        if any(t.type_name == "Q8_0" and len(t.shape) == 2 and _hc_q8_name(t.name)
               and not t.name.endswith("_inject.weight") for t in tensors):
            value = True
            break
    if not read:
        return None                                             # nothing was read: no answer, and nothing to keep
    _Q8_HC[key] = value
    return value


# --------------------------------------------------------------------------- what the engine still reads at all

def retired_notes(strata_root: Path | str) -> dict[str, str]:
    """``{name: since}`` of every setting the engine's own register calls "retired" (data/settings-register.json, which
    is scanned from the engine's code: 8 of its 1016 entries are retired in the installed one, e.g. STRATA_DF2_GATE
    "Retired in 0.2.13 (cleanup 4.5, batch D)").  {} when the file is not there."""
    entries = (_cached_read(manager_config.source_dir(Path(strata_root)) / "data" / "settings-register.json") or {}).get("settings")
    out: dict[str, str] = {}
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get("status") == "retired" and entry.get("name"):
            out[str(entry["name"])] = str(entry.get("since") or "?")
    return out


# -------------------------------------------------------------------------------------------- the merged answer

def tail_skip_state(profile: dict, official: dict[str, str], *, rank_default: str = "7") -> dict[str, str]:
    """How the engine will read STRATA_ROUTE_TAIL_SKIP: whose value is in force, and what it does to the answer.

    A rank is what the engine reads: 0 off, 1-9 the rank, anything else off (src/core/expert_source.cpp tail_skip_rank),
    and rank 7 is the engine's own default on a CUDA serve (settings_spec._tail_skip_put says the same of the setting).
    """
    own = (profile.get("env") or {}).get(TAIL_SKIP)
    value, who = (own, "profile") if own is not None else (official.get(TAIL_SKIP), "official")
    if value is None:
        state = f"on (rank {rank_default})"
        return {"state": state, "who": "engine default", "value": rank_default,
                "shown": f"{state} - the engine's own default"}
    rank = str(value).strip()
    state = "off" if rank in ("0", "") else f"on (rank {rank})"
    label = SOURCES[who] if who in ("profile", "official") else "engine default"
    return {"state": state, "who": who, "value": rank, "shown": f"{state} - {label}"}


def hc_q8_state(profile: dict, official: dict[str, str], *, gguf_q8_hc: bool | None) -> dict[str, str]:
    """How the engine will read STRATA_HC_Q8, and who said so - with the engine's own rule (generate.cpp:4445-4450, and
    setup.py:4469-4470 writing nothing) for a value nobody set."""
    own = (profile.get("env") or {}).get(HC_Q8)
    value, who = (own, "profile") if own is not None else ((official.get(HC_Q8), "official") if HC_Q8 in official
                                                           else (None, None))
    if value is None:
        if gguf_q8_hc is None:
            return {"state": "unknown", "who": "engine default", "value": "",
                    "shown": "unknown - no GGUF to read the hyper-connection projections in"}
        state = "on" if gguf_q8_hc else "off"
        why = ("the engine's default: the GGUF ships its hyper-connection projections as Q8_0" if gguf_q8_hc
               else "the engine's default: the GGUF has no Q8_0 hyper-connection projections")
        return {"state": state, "who": "engine default", "value": "1" if gguf_q8_hc else "0",
                "shown": f"{state} - {why}"}
    on = str(value).strip().startswith("1")
    return {"state": "on" if on else "off", "who": who, "value": str(value).strip(),
            "shown": f"{'on' if on else 'off'} - {SOURCES[who]}"}


def official_environment(profile: dict, *, strata_root: Path | str, family: str | None = None,
                         model: str | None = None, ram: float | None = None,
                         gguf_q8_hc: bool | None = None, hip: bool = False, arch: str | None = None,
                         win: bool | None = None) -> dict[str, Any]:
    """Everything the environment of a start is made of, read only - see this module's text.

    ``family`` and ``model`` come from STRATA-TUI.py's reading of a config's identity (it knows how to name a Strata
    model); without them setup's rules cannot apply, and "why" says so.  ``ram``, ``hip``, ``arch``, ``win`` and
    ``gguf_q8_hc`` are for testing and for a second opinion: the RAM, the engine's own name and the GGUF of the model's
    files are read from the live computer and the installed files when nothing is said (``arch`` is never to be read
    from here, so nothing guesses it: on a non-Windows AMD engine the tail skip is left unwritten)."""
    root = Path(strata_root)
    path, cfg = config_for(profile, root)
    base = _env_of(cfg)
    rules, why = setup_rules(family, model, cfg, ram=ram, hip=hip, arch=arch, win=win)
    official = dict(base)
    official.update(rules)                                     # the rules are later and win over the file
    own = {str(k): str(v) for k, v in (profile.get("env") or {}).items()}
    final = dict(official)
    final.update(own)                                          # the profile is the last word
    notes = retired_notes(root)
    if gguf_q8_hc is None:
        gguf_q8_hc = gguf_carries_q8_hc(gguf_shards(profile))
    return {"config": str(path) if path else None, "family": family, "model": model,
            "base": base, "rules": rules, "why": why, "official": official, "profile": own,
            "final": final, "source": {k: ("profile" if k in own else "official") for k in final},
            "retired": {k: notes[k] for k in own if k in notes},
            "tail_skip": tail_skip_state(profile, official),
            "hc_q8": hc_q8_state(profile, official, gguf_q8_hc=gguf_q8_hc)}
