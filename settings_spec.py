"""The settings menu's items: each one's engine option, allowed values, verified default, and what it does and costs.

Every name, value and limit below was read from the Strata checkout (engine help and parser in src/program/generate.cpp,
docs/DETAILS.md, setup.py, serve/server.py, strata_control/drafting.py). Where the source gives no limit, the range is the
one the owner chose (2026-11-05) and is marked "owner range".

The verified defaults are the shipped default profile (profiles-default/qwen3.8-iq3s-dflash2.json), never edited here.
Edits change a copy of a profile dict; the TUI saves it to the profile file (never to Strata's files).
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable

import profiles as P

HERE = Path(__file__).resolve().parent
#: The shipped template of the verified settings; the copy the menu compares with is the read-only verified_file().
TEMPLATE_FILE = HERE / "profiles-default" / "qwen3.8-iq3s-dflash2.json"
VERIFIED_FILE = TEMPLATE_FILE        # kept for the menu's header line; see verified_file()


def verified_file() -> Path:
    """The read-only verified settings (<verified dir>/qwen3.8-iq3s-dflash2.json), made once from the template.
    The file is the reference: an edit to the template later does not change it."""
    try:
        import manager_config
        folder = manager_config.verified_dir()
    except Exception:  # noqa: BLE001 - no manager.env (tests elsewhere): the template is the reference
        return TEMPLATE_FILE
    path = folder / TEMPLATE_FILE.name
    if not path.is_file():
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path.write_bytes(TEMPLATE_FILE.read_bytes())
            P.set_readonly(path)
        except OSError:
            return TEMPLATE_FILE
    return path

#: The MTP drafter's options as Strata's setup writes them (setup.py); not verified by the owner on this PC.
MTP_SETUP = {"--spec": "4", "--spec-min-p": "0.5"}
#: Flags the drafter choice owns (strata_control/drafting.py DRAFT_FLAGS and MTP_ONLY_FLAGS).
DRAFT_FLAGS = ("--draft", "--draft-model", "--draft-fallback", "--draft-conf", "--draft-cap", "--draft-rule",
               "--draft-mtp-spec", "--draft-mtp-min-p")
MTP_FLAGS = ("--mtp", "--mtp-q4", "--mtp-hnorm", "--mtp-window", "--mtp-draft-vocab", "--spec-min-p")

CONTEXT_MAX = 262144          # docs/DETAILS.md: trained on 262,144 positions; more needs rope scaling, which the TUI does not manage
CONTEXT_MIN = 4096            # the engine's own default --max-context (generate.cpp help)
KV_RESIDENT_MIN = 20480       # engine help "(min 20480)" (owner chose the help text over the code's 4096)
REFUSAL_LAST_LAYER = 47       # data/experimental-speed-projection/README.md: direction.1 .. direction.47


class Invalid(ValueError):
    """A value the item refuses, with the reason."""


def verified() -> dict:
    return P.load(verified_file())


# ------------------------------------------------------------------------------------------------- argv helpers

def get_flag(prof: dict, flag: str) -> str | None:
    return P.flag_value(prof["args"], flag)


def has_flag(prof: dict, flag: str) -> bool:
    return any(g[0] == flag for g in P.groups(prof["args"]))


def set_flag(prof: dict, flag: str, value: str | None) -> None:
    """Sets ``flag value`` in place of the old group (kept at its position), appends it when new, removes it on None.
    ``value == ""`` sets a flag without a value."""
    out, done = [], False
    for g in P.groups(prof["args"]):
        if g[0] != flag:
            out.append(g)
        elif value is not None and not done:
            out.append([flag] + ([value] if value != "" else []))
            done = True
    if value is not None and not done:
        out.append([flag] + ([value] if value != "" else []))
    prof["args"] = [t for g in out for t in g]


def _int(text: str, what: str) -> int:
    try:
        return int(str(text).strip().replace(",", "").replace("_", ""))
    except ValueError:
        raise Invalid(f"{what}: '{text}' is not a whole number") from None


def _float(text: str, what: str) -> float:
    try:
        return float(str(text).strip())
    except ValueError:
        raise Invalid(f"{what}: '{text}' is not a number") from None


# ------------------------------------------------------------------------------------------------- items

@dataclass
class Item:
    key: str
    group: str
    label: str                      # the option as Strata names it
    desc: str                       # what it does and what it costs
    get: Callable[[dict], str]      # the value shown (and compared with the verified default)
    put: Callable[[dict, str], None] | None = None   # sets a value (raises Invalid); None: shown only
    choices: tuple = ()             # presets; free input is allowed when `free`
    free: bool = False
    hint: str = ""                  # allowed values, for the input prompt
    locked: str = ""                # why it cannot be changed here
    when: Callable[[dict], bool] = field(default=lambda p: True)    # shown only in this state
    restore: Callable[[dict, dict], None] | None = None             # put the verified value back (default: put(get(verified)))
    dynamic: bool = False           # the presets come from files of this profile: filled by with_dynamic() when the menu opens


def _flag_item(key, group, flag, desc, *, choices=(), free=False, hint="", check=None, when=lambda p: True, unset="(not set)"):
    def get(p):
        v = get_flag(p, flag)
        return unset if v is None else v

    def put(p, text):
        text = str(text).strip()
        value = check(text, p) if check else text
        set_flag(p, flag, value)

    def restore(p, v):
        set_flag(p, flag, get_flag(v, flag))

    return Item(key, group, flag, desc, get, put, choices, free, hint, when=when, restore=restore)


def _check_context(text, p):
    n = _int(text, "--max-context")
    if not CONTEXT_MIN <= n <= CONTEXT_MAX:
        raise Invalid(f"--max-context must be {CONTEXT_MIN}-{CONTEXT_MAX} (above {CONTEXT_MAX} needs rope scaling, not managed here)")
    kr = get_flag(p, "--kv-resident")
    if kr and kr.isdigit() and int(kr) > n:
        raise Invalid(f"--kv-resident ({kr}) is larger than this context; lower it first")
    return str(n)


def _check_kv_resident(text, p):
    n = _int(text, "--kv-resident")
    ctx = int(get_flag(p, "--max-context") or 4096)
    if n != 0 and not KV_RESIDENT_MIN <= n <= ctx:
        raise Invalid(f"--kv-resident must be 0 (all of the K/V in VRAM) or {KV_RESIDENT_MIN}-{ctx} (the context)")
    if n != 0 and has_flag(p, "--kv-grow"):
        raise Invalid("--kv-grow is on, and the engine runs it only with --kv-resident 0: turn --kv-grow off first")
    return str(n)


def _set_kv_grow(p, text):
    on = _onoff(text, "--kv-grow")
    kr = get_flag(p, "--kv-resident")
    if on and kr not in (None, "0"):
        raise Invalid(f"--kv-grow needs --kv-resident 0 (the whole K/V in VRAM); with --kv-resident {kr} the engine turns it off "
                      "by itself (generate.cpp: 'kv-grow is off')")
    set_flag(p, "--kv-grow", "" if on else None)


def _check_kv(text, p):
    if text not in ("fp16", "int8", "q4_0", "k8v4"):
        raise Invalid("--kv takes fp16, int8, q4_0 or k8v4 (the engine refuses anything else)")
    return text


def _check_prefill(text, p):
    if text in ("auto", "auto:16384", "auto:32768"):
        return text
    n = _int(text, "--prefill")
    if not 1024 <= n <= 32768:
        raise Invalid("--prefill: auto, auto:16384, auto:32768, or a chunk of 1024-32768 tokens (owner range)")
    return str(n)


def _check_reserve(text, p):
    n = _int(text, "--vram-reserve-mib")
    if not 0 <= n <= 4096:
        raise Invalid("--vram-reserve-mib must be 0-4096 MiB (owner range)")
    return str(n)


def _check_pool_workers(text, p):
    n = _int(text, "--pool-workers")
    if not 1 <= n <= 64:
        raise Invalid("--pool-workers must be 1-64 (CPU lane threads; unset = one a physical core but the host's)")
    return str(n)


def _check_expert_cache(text, p):
    if text == "auto":
        return text
    n = _int(text, "--expert-cache")
    if n < 0:
        raise Invalid("--expert-cache takes auto or a number of experts >= 0 (0 = none on the GPU)")
    return str(n)


def _check_spec(text, p):
    n = _int(text, "--spec")
    if not 2 <= n <= 8:
        raise Invalid("--spec must be 2-8 (the engine refuses a window above 8 tokens)")
    return str(n)


def _check_conf(text, p):
    x = _float(text, "--draft-conf")
    if not 0 <= x <= 1:
        raise Invalid("--draft-conf must be 0-1 (0 = use --spec-min-p)")
    return f"{x:g}"


def _check_min_p(text, p):
    x = _float(text, "--spec-min-p")
    if not 0 <= x <= 1:
        raise Invalid("--spec-min-p must be 0-1")
    return f"{x:g}"


def _check_file(flag):
    def check(text, p):
        text = text.strip().strip('"')
        if not Path(text).is_file():
            raise Invalid(f"{flag}: no such file: {text}")
        return text
    return check


# --- the drafter choice: rewrites the drafter's own flags as a group

def drafting_of(p: dict) -> str:
    return p.get("drafting", "auto")


def set_drafting(p: dict, mode: str, v: dict | None = None) -> None:
    """dflash2 / mtp / off / auto, with the drafter's options of that choice. A switch stashes the options it removes in the profile
    ("drafter_options"), so switching back brings the person's own values back; else the verified ones (dflash2) or setup's (mtp).
    auto: the MTP folder and setup's MTP options, as setup writes them; Strata then picks the drafter, its window and confidence
    (profiles.run_config leaves these out of user_args for auto, so Strata's choice is not overridden)."""
    if mode == "auto":
        set_drafting(p, "mtp", v)
        p["drafting"] = "auto"
        return
    if mode not in ("dflash2", "mtp", "off"):
        raise Invalid("the drafter is dflash2, mtp, off or auto")
    v = v or verified()
    old = drafting_of(p)
    stash = p.setdefault("drafter_options", {})
    owned = set(DRAFT_FLAGS) | set(MTP_FLAGS)
    if old in ("dflash2", "mtp"):
        stash[old] = [t for g in P.groups(p["args"]) if g[0] in owned or (g[0] == "--spec") for t in g]
    spec_now = get_flag(p, "--spec")
    p["args"] = [t for g in P.groups(p["args"]) if g[0] not in owned for t in g]
    if mode == "dflash2":
        src = stash.get("dflash2") or [t for g in P.groups(v["args"]) if g[0] in owned or g[0] == "--spec" for t in g]
    elif mode == "mtp":
        vocab = get_flag(v, "--mtp-draft-vocab")
        src = stash.get("mtp") or ["--mtp", str(Path(vocab).parent), "--spec", MTP_SETUP["--spec"],
                                   "--spec-min-p", MTP_SETUP["--spec-min-p"]]
    else:
        src = ["--spec", spec_now] if spec_now else []
    for g in P.groups(src):
        if g[0] == "--spec":
            set_flag(p, "--spec", g[1])
        else:
            p["args"] += g
    if mode == "off" and spec_now and not has_flag(p, "--spec"):
        set_flag(p, "--spec", spec_now)
    p["drafting"] = mode


# --- the DFlash2 drafter's pack: the drafter files of the model's own folder

def dflash2_dir(prof: dict) -> Path | None:
    """Where this profile's DFlash2 files are: the model data folder's drafter folder (strata_control/drafting.py FOLDER,
    next to ``mtp``), said by Strata when it is on the path and by the pack path itself when it is not
    (``<data>/packs/<tag>`` -> ``<data>/dflash2``). None when the profile names no pack or the folder is not on this PC."""
    pack = (prof.get("model") or {}).get("pack")
    if not pack:
        return None
    folder, data = "dflash2", None
    try:
        from strata_control import drafting as D
        folder, data = D.FOLDER, D.data_dir_of(["--pack", str(pack)])
    except Exception:  # noqa: BLE001 - another Strata: the same answer from the pack path itself
        pass
    if data is None:
        parents = Path(str(pack)).parents
        data = parents[1] if len(parents) >= 2 else None
    folder = Path(data) / folder if data else None
    return folder if folder and folder.is_dir() else None


#: the plain Q4_0 pack is the intermediate file the stock one is converted from (Q4_0 selector rows are the stock pack):
#: it is not offered as a preset, but its file name or path still picks it
INTERMEDIATE_SUFFIX = ".q4_0.pack"


def dflash2_packs(prof: dict, *, every: bool = False) -> list[Path]:
    """The drafter files to choose from (``*.pack`` of that folder): the stock pack first, then the tuned one, then the
    other files by name; [] when the folder is not here. The order says which preset word is [a], [b]... in the menu.
    The intermediate plain Q4_0 pack is left out unless every=True (or the profile runs it now)."""
    folder = dflash2_dir(prof)
    try:
        paths = sorted(folder.glob("*.pack")) if folder else []
    except OSError:
        return []
    if not every:
        current = str(get_flag(prof, "--draft-model") or "")
        paths = [p for p in paths if not p.name.endswith(INTERMEDIATE_SUFFIX) or str(p) == current]
    order = {"stock (selq4)": 0, "tuned (strata1)": 1}
    return sorted(paths, key=lambda p: (order.get(pack_name(prof, str(p)), 2), str(p)))


def pack_name(prof: dict, value: Any) -> str:
    """Strata's short words for a drafter file: its tuned pack and its stock one are told apart by their own names
    (drafting.py TUNED_NAME / CONVERTED_NAME, and the tuned one carries ".strata1." in every name Strata ships); any other
    file is shown by its own name, so a pack Strata knows nothing about can still be picked by its file name."""
    if not value:
        return "(not set)"
    name = Path(str(value)).name
    tuned, stock = "", ""
    try:
        from strata_control import drafting as D
        tuned, stock = D.TUNED_NAME, D.CONVERTED_NAME
    except Exception:  # noqa: BLE001 - no Strata on the path: only the names on disk
        pass
    if name == tuned or ".strata1." in name:
        return "tuned (strata1)"
    if name == stock or (name.endswith(".q4_0-selq4.pack") and ".strata1." not in name):
        return "stock (selq4)"
    if name.startswith("dflash2-0.1.60"):
        return "0.1.60 (same file as selq4)"            # a renamed copy of the stock pack, kept with the 0.1.60 backup
    return name[:-len(".pack")] if name.endswith(".pack") else name


def pack_choices(prof: dict) -> tuple:
    """The presets of the drafter pack: one word per drafter file of this profile's folder. Two files that would be shown
    by the same word keep their file names, so a choice can never be ambiguous."""
    paths = dflash2_packs(prof)
    words = [pack_name(prof, str(p)) for p in paths]
    if len(set(words)) != len(words):
        words = [p.name for p in paths]
    return tuple(words)


def pack_by_word(prof: dict) -> dict:
    """The drafter files by every word that picks one (their preset word, their file name, their name without .pack),
    all readable without case (the menu's input does not care about it)."""
    out: dict[str, Path] = {}
    for word, path in zip(pack_choices(prof), dflash2_packs(prof)):
        for key in (word, path.name, path.name[:-len(".pack")] if path.name.endswith(".pack") else path.name):
            out.setdefault(key.lower(), path)
    for path in dflash2_packs(prof, every=True):                 # the files not offered as presets, by their names
        word = pack_name(prof, str(path))
        for key in (word, path.name, path.name[:-len(".pack")] if path.name.endswith(".pack") else path.name):
            out.setdefault(key.lower(), path)
    return out


def set_pack(prof: dict, text: str) -> None:
    """Picks the DFlash2 drafter file: the menu's word for it, its file name, or a path. Only "--draft-model" changes;
    every other option of the profile stays as it is (strata_control/drafting.py apply: an explicit --draft-model in the
    run config's user_args is taken over Strata's own choice, and Strata refuses to start when that file is not there)."""
    t = str(text).strip().strip('"')
    if not t:
        raise Invalid("the drafter pack: pick one of the words shown, or name a file")
    found = pack_by_word(prof)
    hit = found.get(t.lower())
    if hit is None and (Path(t).is_absolute() or "\\" in t or "/" in t or t.lower().endswith(".pack")):
        path = Path(t)
        if not path.is_file():
            raise Invalid(f"no drafter file there: {path}")
        hit = path
    if hit is None:
        near = sorted(k for k in found if t.lower() in k)
        if len({found[k] for k in near}) == 1:                   # several words of one and the same file
            hit = found[near[0]]
        elif near:
            raise Invalid(f"'{text}' names several drafter files: " + ", ".join(near) + " (say which one)")
    if hit is None:
        raise Invalid(f"no drafter pack named '{text}'. pick " + (", ".join(pack_choices(prof)) or "a file in " + str(dflash2_dir(prof) or "the drafter folder") + ", or a path"))
    if not Path(hit).is_file():
        raise Invalid(f"Strata will not start without the drafter file: {hit}")
    set_flag(prof, "--draft-model", str(hit))


# --- vision

def vision_mode(p: dict) -> str:
    return (p.get("vision") or {}).get("mode", "off")


def set_vision_on(p: dict, text: str, v: dict | None = None) -> None:
    on = _onoff(text, "--vision")
    vis = p.setdefault("vision", {})
    if on:
        if vis.get("mode", "off") == "off":
            vv = (v or verified()).get("vision") or {}
            vis["mode"] = vis.get("last_mode") or "cpu"
            vis.setdefault("mmproj", vv.get("mmproj"))
            vis.setdefault("threads", vv.get("threads", 6))
            vis.setdefault("max_tokens", vv.get("max_tokens", 300))
        if not vis.get("mmproj"):
            raise Invalid("no mmproj file is set for the picture reader")
        set_flag(p, "--vision", "")
    else:
        if vis.get("mode", "off") != "off":
            vis["last_mode"] = vis["mode"]
        vis["mode"] = "off"
        set_flag(p, "--vision", None)


def _onoff(text: str, what: str) -> bool:
    t = str(text).strip().lower()
    if t in ("on", "1", "true", "yes", "开"):
        return True
    if t in ("off", "0", "false", "no", "关"):
        return False
    raise Invalid(f"{what}: on or off")


def set_vision_device(p: dict, text: str) -> None:
    if vision_mode(p) == "off":
        raise Invalid("turn --vision on first")
    if text not in ("cpu", "gpu"):
        raise Invalid("the picture reader runs on cpu or gpu")
    p["vision"]["mode"] = text


def set_vision_tokens(p: dict, text: str) -> None:
    n = _int(text, "image tokens")
    if not 0 <= n <= 4096:
        raise Invalid("image tokens must be 0-4096 (0 = no limit; owner range)")
    p.setdefault("vision", {})["max_tokens"] = n


# --- environment

def _tail_skip_put(p: dict, text: str) -> None:
    """STRATA_ROUTE_TAIL_SKIP: unset = the engine default (rank 7 on CUDA serve), 0 = off, 1-9 = the rank (src/core/expert_source.cpp
    tail_skip_rank: any other value is read as 0)."""
    t = str(text).strip().lower()
    env = p.setdefault("env", {})
    if t in ("default", ""):
        env.pop("STRATA_ROUTE_TAIL_SKIP", None)
        return
    n = _int(t, "STRATA_ROUTE_TAIL_SKIP")
    if not 0 <= n <= 9:
        raise Invalid("STRATA_ROUTE_TAIL_SKIP: default, 0 (off) or a rank 1-9 (the engine reads anything else as 0)")
    env["STRATA_ROUTE_TAIL_SKIP"] = str(n)


def _route_prior_put(p: dict, text: str) -> None:
    x = _float(text, "STRATA_ROUTE_PRIOR")
    if not 0 <= x <= 2.0:
        raise Invalid("STRATA_ROUTE_PRIOR must be 0-2.0 (0 = off; owner range)")
    p.setdefault("env", {})["STRATA_ROUTE_PRIOR"] = f"{x:g}"


def _prefill_warm_put(p: dict, text: str) -> None:
    """STRATA_PREFILL_WARM: unset = the engine default (on since engine 0.1.65: the BF16/FP16 GEMM libraries load
    before the expert cache, so the cache gets fewer slots), off = "0" (they load at the first long prompt instead)."""
    t = str(text).strip().lower()
    env = p.setdefault("env", {})
    if t in ("default", "", "on", "1"):
        env.pop("STRATA_PREFILL_WARM", None)
    elif t in ("off", "0"):
        env["STRATA_PREFILL_WARM"] = "0"
    else:
        raise Invalid("STRATA_PREFILL_WARM: default (on) or off")


def set_server_option(p: dict, key: str, text: str) -> None:
    """on/off stores a boolean; follow Strata omits the key (server.py:4871 defaults false)."""
    value = None if text == "follow Strata" else _onoff(text, key)
    server = p.setdefault("server", {})
    if value is None:
        server.pop(key, None)
    else:
        server[key] = value
    if not server:
        p.pop("server")


def tuned_pack_status(p: dict) -> str:
    """Whether Strata's tuned DFlash2 pack can apply to this profile's model on a CUDA card, and whether the file is here.
    Read from the installed Strata (strata_control/drafting.py); "unknown" when that Strata has no tuned drafter."""
    try:
        from strata_control import drafting as D
    except Exception:  # noqa: BLE001 - no Strata on the path
        return "unknown"
    try:
        model = p.get("model_name") or ""
        key = model[len(D.MODEL_PREFIX):] if model.startswith(D.MODEL_PREFIX) else model
        entries = [e for k, e in D.SET_DEFAULTS.items() if k[:2] == ("cuda", key) and e.tuned]
        classes = [(k[2], e) for k, e in D.CLASS_DEFAULTS.items() if k[:2] == ("cuda", key) and e.tuned]
        where = sorted({e.where or "every card" for e in entries} | {c for c, _ in classes})
        data_dir = D.data_dir_of(P.engine_argv(p, Path(".")))
        here = bool(data_dir) and D.tuned_ok(data_dir)
    except Exception:  # noqa: BLE001 - another Strata version: say so instead of failing the menu
        return "unknown"
    use = ("for this model on: " + ", ".join(where)) if where else "not for this model"
    return f"{use}; file {'downloaded' if here else 'not downloaded'}"


# --- refusal vector

def _refusal(p):
    return {**P.REFUSAL_DEFAULT, **(p.get("refusal") or {})}


def set_refusal_on(p, text):
    p["refusal"] = {**_refusal(p), "enabled": _onoff(text, "refusal vector")}


def set_refusal_scale(p, text):
    t = str(text).strip().lower()
    if t in ("off", "关", "0"):
        p["refusal"] = {**_refusal(p), "enabled": False}
        return
    x = _float(text, "strength")
    if not 0 < x <= 1.0:
        raise Invalid("strength must be above 0 and at most 1.0 (0 or 'off' turns the vector off)")
    p["refusal"] = {**_refusal(p), "scale": x}


def set_refusal_vector(p, text):
    t = str(text).strip().strip('"')
    if t != "builtin" and not Path(t).is_file():
        raise Invalid(f"no such file: {t} (or 'builtin' for Strata's own vector)")
    p["refusal"] = {**_refusal(p), "vector": t or "builtin"}


def set_refusal_layers(p, text):
    parts = str(text).replace("-", " ").replace(",", " ").split()
    if len(parts) != 2:
        raise Invalid("layers: two numbers, first and last (e.g. 4 44)")
    a, b = _int(parts[0], "first layer"), _int(parts[1], "last layer")
    if not 1 <= a <= b <= REFUSAL_LAST_LAYER:
        raise Invalid(f"layers must satisfy 1 <= first <= last <= {REFUSAL_LAST_LAYER} (the vector has direction.1-47)")
    p["refusal"] = {**_refusal(p), "layers": [a, b]}


def set_port(p, text):
    n = _int(text, "port")
    if not 1024 <= n <= 65535:
        raise Invalid("port must be 1024-65535")
    p["port"] = n


def _is(mode):
    return lambda p: drafting_of(p) == mode


def _copy_key(path):
    def restore(p, v):
        cur, src = p, v
        for k in path[:-1]:
            cur = cur.setdefault(k, {})
            src = src.get(k) or {}
        if path[-1] in src:
            cur[path[-1]] = copy.deepcopy(src[path[-1]])
        else:
            cur.pop(path[-1], None)
    return restore


ITEMS: list[Item] = [
    # 1 context and KV
    _flag_item("max_context", "1 Context & KV", "--max-context",
               "Longest conversation in tokens. Larger fits longer chats, but the K/V takes more VRAM/RAM and leaves fewer expert cache slots.",
               choices=("32768", "65536", "131072", "262144"), free=True, hint=f"{CONTEXT_MIN}-{CONTEXT_MAX}", check=_check_context),
    _flag_item("kv", "1 Context & KV", "--kv",
               "K/V storage precision. int8 uses half of fp16's VRAM; q4_0 halves it again with slightly lower precision; k8v4 = int8 K + q4_0 V (816 B per cell against int8's 1,056).",
               choices=("fp16", "int8", "q4_0", "k8v4"), check=_check_kv),
    _flag_item("kv_resident", "1 Context & KV", "--kv-resident",
               "K/V cells of each QSA layer kept in VRAM; the rest lives in pinned RAM and the VRAM saved goes to the expert cache. 0 = all of it in VRAM. Too small and long chats read K/V from RAM.",
               free=True, hint=f"0 or {KV_RESIDENT_MIN}-<max-context>", check=_check_kv_resident, unset="0 (not set)"),
    Item("kv_grow", "1 Context & KV", "--kv-grow",
         "The K/V takes VRAM only for the cells in use; the rest goes to the expert cache and is given back as the chat grows. The engine runs it only on one GPU, with --expert-profile and --kv-resident 0 (all K/V in VRAM); otherwise it turns it off by itself.",
         lambda p: "on" if has_flag(p, "--kv-grow") else "off", _set_kv_grow, choices=("off", "on"),
         restore=lambda p, v: set_flag(p, "--kv-grow", "" if has_flag(v, "--kv-grow") else None)),
    _flag_item("prefill", "1 Context & KV", "--prefill",
               "Chunk size for reading prompts. auto = the largest chunk the expert cache can lend (up to 8192); auto:16384/32768 allow bigger chunks: long prompts read faster but borrow more expert slots.",
               choices=("auto", "auto:16384", "auto:32768"), free=True, hint="auto | auto:16384 | auto:32768 | 1024-32768",
               check=_check_prefill),
    # 2 vision
    Item("vision", "2 Vision", "--vision",
         "Accept pictures. On keeps the picture reader resident (the CPU reader uses RAM); off saves that but the model cannot see images.",
         lambda p: "on" if vision_mode(p) != "off" else "off", set_vision_on, choices=("on", "off"),
         restore=lambda p, v: set_vision_on(p, "on" if vision_mode(v) != "off" else "off", v)),
    Item("vision_device", "2 Vision", "vision reader",
         "Run the picture reader on the CPU or the GPU. NVIDIA cards under 24 GB default to CPU: the GPU reader takes about 850 expert slots (about 5% of decode speed); the CPU reader encodes each picture more slowly.",
         lambda p: vision_mode(p), set_vision_device, choices=("cpu", "gpu"),
         when=lambda p: vision_mode(p) != "off",
         restore=lambda p, v: set_vision_device(p, vision_mode(v)) if vision_mode(p) != "off" else None),
    Item("vision_tokens", "2 Vision", "image tokens (vision.max_tokens)",
         "The most tokens one picture becomes. Default CPU 300 / GPU 1024; more keeps more detail (small text, charts) but encodes slower and uses more context. 0 = no limit.",
         lambda p: str((p.get("vision") or {}).get("max_tokens", "300 (cpu default)")), set_vision_tokens,
         choices=("300", "512", "1024"), free=True, hint="0-4096 (0 = no limit)",
         when=lambda p: vision_mode(p) != "off", restore=_copy_key(("vision", "max_tokens"))),
    # 3 speculative decoding
    Item("drafting", "3 Drafting", "drafter",
         "How the next tokens are guessed. dflash2 = the block drafter; mtp = the model's own draft layer (options from Strata setup's defaults, not verified on this PC); off = no drafter (prompt lookup still runs); "
         "auto = Strata picks per model and card class, with its own window and confidence (0.1.58 on a 12 GB card: IQ3_S -> MTP, UD-IQ4_XS-v31 -> DFlash2 + tuned pack, others -> DFlash2).",
         drafting_of, lambda p, t: set_drafting(p, t), choices=("dflash2", "mtp", "off", "auto"),
         restore=lambda p, v: set_drafting(p, drafting_of(v), v)),
    Item("tuned_pack", "3 Drafting", "tuned drafter pack",
         "Strata's fine-tuned DFlash2 drafter (0.1.58, +11% accepted drafts on the 4-bit Unsloth sets). Strata itself uses it where the model and card class have an entry and the file "
         "is downloaded (`strata drafting fetch`); a profile cannot force it.",
         lambda p: tuned_pack_status(p), when=lambda p: drafting_of(p) in ("dflash2", "auto"),
         locked="Shown only: Strata chooses the tuned pack itself (drafting.py SET_DEFAULTS / CLASS_DEFAULTS)."),
    Item("draft_model", "3 Drafting", "--draft-model",
         "The DFlash2 drafter file: the drafter files of this model's folder (strata_control/drafting.py FOLDER, next to mtp), by their short name. "
         "An explicit file here is the drafter the engine starts with (drafting.py apply takes the --draft-model of the run config over its own choice), so the "
         "tuned pack runs only when it is picked here; nothing else of the profile changes.",
         lambda p: pack_name(p, get_flag(p, "--draft-model")), set_pack,
         choices=(), free=True, hint="a word above, or a path", dynamic=True, when=_is("dflash2"),
         restore=lambda p, v: set_flag(p, "--draft-model", get_flag(v, "--draft-model"))),
    _flag_item("mtp_draft_vocab", "3 Drafting", "--mtp-draft-vocab",
               "The token subset file of the draft head (DFlash2 needs it).", free=True, hint="an existing file",
               check=_check_file("--mtp-draft-vocab"), when=_is("dflash2")),
    _flag_item("spec", "3 Drafting", "--spec",
               "The most tokens guessed per verify round. Larger is faster when guesses land and wastes more work when they miss.",
               choices=("4", "6", "8"), free=True, hint="2-8", check=_check_spec, when=lambda p: drafting_of(p) in ("dflash2", "mtp")),
    _flag_item("draft_conf", "3 Drafting", "--draft-conf",
               "DFlash2's confidence cutoff: the window ends where the guesses' combined probability falls below it. High = short windows, more hits; low = long windows, more wasted work. 0 = use --spec-min-p.",
               choices=("0.35", "0.5", "0.8"), free=True, hint="0-1", check=_check_conf, when=_is("dflash2")),
    Item("draft_fallback", "3 Drafting", "--draft-fallback",
         "Whether to fall back to the MTP when DFlash2 cannot start.", lambda p: get_flag(p, "--draft-fallback") or "(not set)", when=_is("dflash2"),
         locked="Started through Strata's server, dflash2 always gets --draft-fallback none (drafting.py engine_flags); mtp cannot take effect that way."),
    _flag_item("spec_min_p", "3 Drafting", "--spec-min-p",
               "How sure the MTP draft layer must be to extend the window by another token. High = short windows, more hits.", free=True, hint="0-1",
               check=_check_min_p, when=_is("mtp")),
    # 4 VRAM and experts
    _flag_item("vram_reserve", "4 VRAM & experts", "--vram-reserve-mib",
               "VRAM left for other programs and the driver. More is safer (less risk of a full card slowing down) but leaves fewer expert cache slots.",
               free=True, hint="0-4096", check=_check_reserve),
    _flag_item("expert_cache", "4 VRAM & experts", "--expert-cache",
               "Experts kept in VRAM. auto = fill the free VRAM; a fixed number leaves VRAM for other programs.",
               choices=("auto",), free=True, hint="auto or a number >= 0 (format checked only)", check=_check_expert_cache),
    _flag_item("pool_workers", "4 VRAM & experts", "--pool-workers",
               "CPU lane threads: the engine's CPU expert pool workers, for the experts not in VRAM. Unset = one a physical core "
               "but the host thread's (5 on a 6-core CPU). More than the physical cores uses the hyper-threads, which share the "
               "memory bandwidth; measure before keeping it.",
               free=True, hint="1-64 (unset = engine default)", check=_check_pool_workers),
    Item("route_prior", "4 VRAM & experts", "STRATA_ROUTE_PRIOR",
         "Routing prefers experts already in VRAM (environment variable). Faster decode on small cards; Strata's docs note repetition and weaker results in long agent sessions (#4402). 0 = off.",
         lambda p: (p.get("env") or {}).get("STRATA_ROUTE_PRIOR", "(not set = off)"), _route_prior_put,
         choices=("0", "1.5", "2.0"), free=True, hint="0-2.0",
         restore=_copy_key(("env", "STRATA_ROUTE_PRIOR"))),
    Item("route_tail_skip", "4 VRAM & experts", "STRATA_ROUTE_TAIL_SKIP",
         "Skips a missed expert that every token of a verify window routes at this rank or lower (default 7 on CUDA): +10-20% decode on 12-16 GB cards, "
         "answers differ slightly. Strata's setup turns it off (0) for Unsloth files whose experts are all in RAM, to keep them closer to the file.",
         lambda p: (p.get("env") or {}).get("STRATA_ROUTE_TAIL_SKIP", "default (7 = on)"), _tail_skip_put,
         choices=("default", "0", "7"), free=True, hint="default, 0 (off) or 1-9",
         restore=_copy_key(("env", "STRATA_ROUTE_TAIL_SKIP"))),
    Item("prefill_warm", "4 VRAM & experts", "STRATA_PREFILL_WARM",
         "Engine 0.1.65+ warms the BF16/FP16 GEMM libraries before the expert cache is sized: about 0.2 GiB less cache "
         "(2302 -> 2192 slots on a 12 GB card) but more VRAM left after loading. off = the libraries load at the first "
         "long prompt instead (more slots, tighter VRAM, as in 0.1.64).",
         lambda p: "off" if (p.get("env") or {}).get("STRATA_PREFILL_WARM") == "0" else "default (on)", _prefill_warm_put,
         choices=("default", "off"), hint="default (on) or off",
         restore=_copy_key(("env", "STRATA_PREFILL_WARM"))),
    # 5 refusal control
    Item("refusal", "5 Refusal vector", "refusal vector",
         "Removes the model's refusal direction (Strata's experimental speed projection). The model declines far fewer requests: a safety behaviour is removed and you are responsible for the output; Strata measured 0.2-0.4% more time per token.",
         lambda p: "on" if _refusal(p)["enabled"] else "off", set_refusal_on, choices=("off", "on"),
         restore=lambda p, v: set_refusal_on(p, "on" if _refusal(v)["enabled"] else "off")),
    Item("refusal_vector", "5 Refusal vector", "vector file",
         "Vector source: builtin = Strata's own (data/experimental-speed-projection/), or an external controlvector GGUF.",
         lambda p: _refusal(p)["vector"], set_refusal_vector, choices=("builtin",), free=True, hint="builtin or a file path",
         restore=lambda p, v: set_refusal_vector(p, _refusal(v)["vector"])),
    Item("refusal_scale", "5 Refusal vector", "strength",
         "How much of the refusal direction is removed: 1.0 all of it, 0.5 half. Higher means fewer refusals and a larger effect on ordinary answers.",
         lambda p: f"{float(_refusal(p)['scale']):g}", set_refusal_scale, choices=("0.5", "0.75", "1.0"), free=True,
         hint="above 0 to 1.0 (0/off turns it off)", restore=lambda p, v: set_refusal_scale(p, str(_refusal(v)["scale"]))),
    Item("refusal_layers", "5 Refusal vector", "--control-vector-layer-range",
         "The layers after which the direction is removed. Strata's docs use 4-44 for the builtin vector; a wider range is stronger and affects ordinary answers more.",
         lambda p: "{} {}".format(*_refusal(p)["layers"]), set_refusal_layers, free=True, hint=f"first last, 1-{REFUSAL_LAST_LAYER}",
         restore=lambda p, v: set_refusal_layers(p, "{} {}".format(*_refusal(v)["layers"]))),
    # 6 other
    Item("reasoning_close_retry", "6 Other", "Reasoning close retry",
         "If the model stops during thinking without an answer, the server adds the thinking-end marker and lets it answer again, at most once per request.",
         lambda p: ("on" if p["server"]["reasoning_close_retry"] else "off")
         if "reasoning_close_retry" in (p.get("server") or {}) else "follow Strata",
         lambda p, t: set_server_option(p, "reasoning_close_retry", t), choices=("on", "off", "follow Strata"),
         restore=_copy_key(("server", "reasoning_close_retry"))),
    Item("port", "6 Other", "port", "The API port. After a change, clients (and STRATA_API in manager.env) must use the new port.",
         lambda p: str(p["port"]), set_port, choices=("8080",), free=True, hint="1024-65535",
         restore=lambda p, v: set_port(p, str(v["port"]))),
]


def visible(prof: dict) -> list[Item]:
    return [i for i in ITEMS if i.when(prof)]


def with_dynamic(items: list[Item], prof: dict) -> list[Item]:
    """The menu's items with the presets of the dynamic ones filled from this profile's files (the drafter pack's files on
    this PC). A copy of the item: the shared ITEMS keep their own presets, so a second profile cannot leak its files here."""
    return [replace(i, choices=pack_choices(prof)) if i.dynamic else i for i in items]


# ---------------------------------------------------------------- the environment a start runs with (official_env.py)
#
# The rows of the group "0 Official env" of the settings menu, built for one profile from the answer of
# official_env.official_environment() (STRATA-TUI.py's official_info()): what the engine's environment would be when
# Strata starts the model itself, plus which of your values replace what. Nothing here reads a file: the answer comes in
# `info`, and nothing is written by these rows beyond the profile's own "env".

ENV_GROUP = "0 Official env"
TAIL_SKIP = "STRATA_ROUTE_TAIL_SKIP"
HC_Q8 = "STRATA_HC_Q8"

#: what a three-way switch may be set to; "follow official" writes nothing in the profile
ENV_FOLLOW = "follow official"
ENV_VALUES = ("on", "off", ENV_FOLLOW)


def _env_state(var: str, value: str) -> str:
    """The engine's answer to one value of these variables, in its words (a rank for tail skip, a flag for Q8_0)."""
    if var == TAIL_SKIP:
        rank = str(value).strip()
        return "off" if rank in ("0", "") else f"on (rank {rank})"
    return "on" if str(value).strip().startswith("1") else "off"


def _env_switch_put(var: str, on_value: str, off_value: str):
    def put(p: dict, text: str) -> None:
        t = str(text).strip().lower()
        env = p.setdefault("env", {})
        if t == ENV_FOLLOW:
            env.pop(var, None)                     # the official layer, and the engine itself, decide this one
        elif t in ("on", "1", "true", "yes"):
            env[var] = on_value
        elif t in ("off", "0", "false", "no"):
            env[var] = off_value
        else:
            raise Invalid(f"{var}: on, off or {ENV_FOLLOW}")
    return put


def _env_switch(key: str, var: str, label: str, desc: str, on_value: str, off_value: str) -> Item:
    """A three-way switch of one environment variable: on, off, or leave the decision to Strata (and to the engine).

    Nothing that these rows show is a guess: "follow official" is the answer for a profile that names no value of its
    own, which is exactly what the official layer and the engine decide for them (see the shown rows below, and the
    main menu's lines for the value in force and who says so)."""
    def get(p: dict) -> str:
        own = (p.get("env") or {}).get(var)
        return _env_state(var, own) if own is not None else ENV_FOLLOW

    def restore(p: dict, v: dict) -> None:
        own = (v.get("env") or {}).get(var)
        env = p.setdefault("env", {})
        env.pop(var, None) if own is None else env.update({var: own})

    return Item(key, ENV_GROUP, label, desc, get, _env_switch_put(var, on_value, off_value), ENV_VALUES,
                restore=restore)


def tail_skip_switch() -> Item:
    """STRATA_ROUTE_TAIL_SKIP as a switch: the engine reads it as a rank, so "on" writes the engine's own rank 7."""
    return _env_switch("tail_skip_official", TAIL_SKIP, "Skip missed tail experts",
                       "Strata's answer for this model as a switch instead of a rank: on writes rank 7 (the rank the "
                       "engine takes when nothing is said), off writes 0, and " + ENV_FOLLOW + " writes nothing at all "
                       "here, so the value Strata made this model for keeps force. The shown row of this variable says "
                       "which value a start runs with and who says so; a rank of your own is 4 VRAM & experts above.",
                       "7", "0")


def hc_q8_switch() -> Item:
    """STRATA_HC_Q8 as a switch: nothing writes it any more (official_env.py cites setup.py:4469-4470), the engine decides."""
    return _env_switch("hc_q8_official", HC_Q8, "Hyper-connection experts in Q8_0",
                       "The layers' hyper-connection down rows in 8-bit instead of 24 times the memory bandwidth "
                       "saved; the engine turns it on by itself when the model ships those rows as Q8_0, and Strata's "
                       "setup writes nothing for it any more (official_env.py cites setup.py:4469-4470 and "
                       "src/program/generate.cpp:4445-4450). " + ENV_FOLLOW + " leaves that answer alone; on or off "
                       "write one value into your profile, and 0 turns the engine's own reading off.",
                       "1", "0")


#: who says the value, in the shown rows (official_env.py's "source" words of this menu)
O_ENV_SOURCE = {"profile": "your profile", "official": "Strata's own (official)"}


def env_rows(info: dict) -> list[Item]:
    """One shown row per variable of the environment a start runs with: its final value and where it came from."""
    out = []
    for var in sorted(info["final"]):
        source = info["source"][var]
        out.append(Item("env:" + var, ENV_GROUP, var + " (shown only)",
                        "The environment a start runs with for the MODEL OF THIS PROFILE: Strata's own values first, "
                        "this profile's env over them. This row is the answer of this model, not of the verified file "
                        "beside it (that file is another model): the row of your own value, where there is one, is "
                        "elsewhere in this menu (prefer cached experts, skip missed tail experts, adaptive DFlash2 "
                        "window), and " + ENV_FOLLOW + " of the switches above gives the value back.",
                        lambda p, var=var, source=source:
                        f"{info['final'][var]} - {O_ENV_SOURCE[source]}",
                        locked="A shown row of what a start will run; change your own value by its own row above."))
    return out


def _env_own(p: dict, var: str) -> str:
    """The value this very profile file names for that variable, and the words for one it names not."""
    value = (p.get("env") or {}).get(var)
    return "(nothing in this file)" if value is None else str(value)


def env_retired(info: dict) -> list[Item]:
    """A row per variable of your profile that the engine does not read any more: it is worth deleting by hand, and
    nothing is deleted here (an older Strata might still read it, and it is your file to keep as you like)."""
    out = []
    for var, since in sorted(info["retired"].items()):
        out.append(Item("retired:" + var, ENV_GROUP, var + " (retired setting)",
                        "The engine's own settings register (data/settings-register.json) says this setting is retired"
                        + (f" ({since})" if since else "") + ": the code that read it is gone, so the value in your "
                        "profile does nothing. Delete it from the profile when you like - the TUI does not touch it, "
                        "because a Strata older than " + str(since or "that version") + " may still read it.",
                        lambda p, var=var: _env_own(p, var) + " - your profile, and the engine ignores it",
                        locked="Shown only: nothing is removed by itself. Edit this profile file to remove it."))
    return out


def env_items(info: dict) -> list[Item]:
    """The rows of the environment group, in the order the menu shows them: the switches, what the engine ignores, and
    the shown rows of every value. `info` is official_env.official_environment's answer for the profile of the menu."""
    return [tail_skip_switch(), hc_q8_switch()] + env_retired(info) + env_rows(info)


def differs(item: Item, prof: dict, v: dict) -> bool:
    return item.get(prof) != item.get(v)


def apply(item: Item, prof: dict, text: str) -> dict:
    """A copy of the profile with the item set to `text` (raises Invalid). The whole profile is validated too."""
    if item.locked or item.put is None:
        raise Invalid(item.locked or "this item is shown only")
    new = copy.deepcopy(prof)
    item.put(new, text)
    try:
        P.validate(new)
    except P.ProfileError as e:
        raise Invalid(str(e)) from None
    return new


def restore(item: Item, prof: dict, v: dict | None = None) -> dict:
    v = v or verified()
    new = copy.deepcopy(prof)
    if item.locked:
        return new
    if item.restore:
        item.restore(new, v)
    elif item.put:
        item.put(new, item.get(v))
    return new


def restore_all(prof: dict, v: dict | None = None) -> dict:
    """The verified settings, keeping this profile's name. (The model files and anything not in the menu come back too.)"""
    v = v or verified()
    new = copy.deepcopy(v)
    new["name"] = prof["name"]
    return new


def changed_items(prof: dict, v: dict | None = None) -> list[str]:
    v = v or verified()
    return [i.label for i in ITEMS if i.when(prof) or i.when(v) if i.get(prof) != i.get(v)]


def same(a: dict, b: dict) -> bool:
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


#: Plain names shown beside each option in the settings menu (the option's own name stays in the second column).
TITLES = {
    "max_context": "Context length", "kv": "KV precision", "kv_resident": "KV kept in VRAM", "kv_grow": "KV grows on demand",
    "prefill": "Prompt chunk size", "vision": "Images", "vision_device": "Image reader on", "vision_tokens": "Tokens per image",
    "drafting": "Drafter", "tuned_pack": "Tuned drafter pack", "draft_model": "DFlash2 pack", "mtp_draft_vocab": "Draft vocabulary", "spec": "Draft window",
    "draft_conf": "DFlash2 confidence", "draft_fallback": "Fallback drafter", "spec_min_p": "MTP confidence",
    "vram_reserve": "VRAM reserve", "expert_cache": "Experts in VRAM", "route_prior": "Prefer cached experts", "route_tail_skip": "Skip missed tail experts",
    "refusal": "Refusal vector", "refusal_vector": "Vector file", "refusal_scale": "Strength", "refusal_layers": "Layers",
    "reasoning_close_retry": "Reasoning close retry", "port": "API port",
    "tail_skip_official": "Tail skip (Strata's answer)", "hc_q8_official": "Q8_0 rows (engine's own answer)",
}


def title(item: Item) -> str:
    return TITLES.get(item.key, item.label)
