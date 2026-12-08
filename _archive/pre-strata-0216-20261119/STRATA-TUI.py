"""STRATA-TUI - a minimal terminal launcher for Strata.

"A small interface, not another layer."

A compact, keyboard-driven terminal interface for an installed Strata checkout:

  model  ->  prepare  ->  start  ->  logs

It does not build a second management stack.  There is no second server, no
reverse proxy, no daemon, and no third-party Python dependency (the main menu's
one live line is polled from Strata's own /metrics and engine log); the launcher draws the screen with plain
ANSI sequences and reuses the official Strata checkout's own logic.

Strata remains the source of truth.  Model support comes from the checkout's
setup.py (MODELS / FAMILIES / GGUF_QUANT / gguf_dir_shards), GGUF verification
comes from its tools/gguf_reader.py, and preparation is a subprocess call to its
setup.py.  If upstream Strata adds or removes a supported quant or family, this
launcher follows the installed checkout rather than a handwritten whitelist.

Your own launch profiles (profiles.py) are the exception on purpose: they live outside the Strata folder,
so an update or a setup run cannot rewrite the engine options you verified; Strata's server still runs them.

STRATA-TUI is a standalone companion to Strata. It reads the installed Strata
capabilities and configuration, and never patches official source files. Custom
variant identity and load helpers live in companion modules in this checkout.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from urllib.request import urlopen

_HERE = Path(__file__).resolve()
TUI_DIR = _HERE.parent                 # this checkout and its local configuration/helpers


def _smash(text: str) -> str:
    import hashlib
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


if str(TUI_DIR) not in sys.path:
    sys.path.insert(0, str(TUI_DIR))
import manager_config as _mcfg        # noqa: E402
import manager_identity               # noqa: E402

ROOT = _mcfg.strata_root()            # the OFFICIAL Strata checkout this launcher drives

SETTINGS_FILE = Path.home() / ".strata-tui.json"
RUNTIME_FILE = Path(tempfile.gettempdir()) / (
    "strata-tui-" + _smash(str(ROOT))[:10] + ".json"
)
LOG_FILE = TUI_DIR / "logs" / "strata-tui.log"
DEFAULT_CONTEXT = 65536
DEFAULT_KV_VRAM = 32768
DEFAULT_KV_RAM = 32768

try:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
except OSError:
    pass


if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import setup as strata_setup
except Exception as e:
    print("Cannot import Strata setup.py (the official checkout at STRATA_ROOT).")
    print(f"STRATA-TUI checkout: {TUI_DIR}; set STRATA_ROOT in {TUI_DIR / 'manager.env'}.")
    print()
    print(e)
    raise SystemExit(1)

try:
    if str(ROOT / "tools") not in sys.path:
        sys.path.insert(0, str(ROOT / "tools"))
    from gguf_reader import GGUFFile
except Exception as e:
    print("Cannot import Strata tools/gguf_reader.py (the official checkout).")
    print(f"This TUI needs the official Strata repository's own GGUF reader.\n\n{e}")
    raise SystemExit(1)

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
GREEN = "\x1b[92m"
YELLOW = "\x1b[93m"
RED = "\x1b[91m"
CYAN = "\x1b[96m"
GRAY = "\x1b[90m"
SPINNER = "|/-\\"          # ASCII spinner: renders everywhere
SPINNER_SECONDS = 0.25   # status-bar animation while an operation runs


# ---------------------------------------------------------------------------
# terminal - a key-driven screen; the main menu repaints only when its text changes.

CLEAR_NEXT = True


def enable_ansi():
    if os.name != "nt":
        return
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-11)
        mode = ctypes.c_uint()
        if k32.GetConsoleMode(h, ctypes.byref(mode)):
            k32.SetConsoleMode(h, mode.value | 0x0004)
    except Exception:
        pass


def full_clear():
    """One explicit full clear: entering a screen, not between live frames."""
    sys.stdout.write("\x1b[2J\x1b[H")
    sys.stdout.flush()


def request_clear():
    """The next paint() starts with a full clear (view switch / modal prompt)."""
    global CLEAR_NEXT
    CLEAR_NEXT = True


def paint(text: str):
    """Paint one complete screen.  Clears the terminal once on a view switch,
    afterwards just moves home, writes the frame and erases leftover rows."""
    global CLEAR_NEXT
    prefix = "\x1b[2J\x1b[H" if CLEAR_NEXT else "\x1b[H"
    # Clear every rendered row before advancing; CSI J only clears below the cursor.
    # This prevents stale suffixes from longer prior frames surviving in-line.
    frame = "\n".join(line + "\x1b[K" for line in text.splitlines())
    if text.endswith("\n"):
        frame += "\n"
    sys.stdout.write(prefix + frame + "\x1b[J")
    sys.stdout.flush()
    CLEAR_NEXT = False


def _decode_windows_key(ch: str) -> str:
    import msvcrt
    if ch in ("\x00", "\xe0"):
        ch2 = msvcrt.getwch()
        return {"H": "UP", "P": "DOWN", "K": "LEFT", "M": "RIGHT", "S": "DEL",
                "I": "PGUP", "Q": "PGDN", "G": "HOME", "O": "END"}.get(ch2, "")
    if ch == "\r":
        return "ENTER"
    if ch == "\x1b":
        return "ESC"
    return ch.lower()


def read_key(timeout: float | None = None) -> str | None:
    """Read one key, or None after `timeout` seconds (None: wait).  The main menu waits one second at a time so its
    live line can refresh; the operation-log page uses it while a process is active."""
    if os.name == "nt":
        import msvcrt
        if timeout is None:
            return _decode_windows_key(msvcrt.getwch())
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if msvcrt.kbhit():
                return _decode_windows_key(msvcrt.getwch())
            time.sleep(0.03)
        return None

    import termios
    import tty
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        if timeout is not None:
            ready, _, _ = select.select([sys.stdin], [], [], timeout)
            if not ready:
                return None
        ch = sys.stdin.read(1)
        if ch == "\x1b":
            ready, _, _ = select.select([sys.stdin], [], [], 0.03)
            if ready:
                seq = sys.stdin.read(2)
                keys = {"[3": "DEL", "[5": "PGUP", "[6": "PGDN"}
                if seq in keys and sys.stdin.read(1) == "~":
                    return keys[seq]
                return {"[A": "UP", "[B": "DOWN", "[C": "RIGHT", "[D": "LEFT",
                        "[H": "HOME", "[F": "END", "OH": "HOME", "OF": "END"}.get(seq, "ESC")
            return "ESC"
        if ch in ("\r", "\n"):
            return "ENTER"
        return ch.lower()
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


# ---------------------------------------------------------------------------
# files / status

def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_settings() -> dict:
    try:
        return read_json(SETTINGS_FILE)
    except Exception:
        return {}


def save_settings(data: dict):
    try:
        SETTINGS_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass










def default_model_root() -> Path:
    settings = load_settings()
    if settings.get("model_root"):
        return Path(settings["model_root"])
    return Path(r"E:\Model") if os.name == "nt" else Path("/mnt/Storage/Model")


def health(port: int, timeout=0.35) -> dict | None:
    try:
        with urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        return data if data.get("service") == "strata" else None
    except Exception:
        return None


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
            return True
    except OSError:
        return False


def cfg_port(cfg: dict) -> int:
    try:
        return int(cfg.get("port", 8080))
    except Exception:
        return 8080


def running_status(configs) -> tuple[int, dict] | None:
    ports = {8080}
    for item in configs:
        if item.kind == "config" and item.cfg:
            ports.add(cfg_port(item.cfg))
    for p in sorted(ports):
        h = health(p)
        if h:
            return p, h
    return None


def arg_value(args: list, key: str) -> str | None:
    if key in args:
        i = args.index(key)
        if i + 1 < len(args):
            return args[i + 1]
    return None


# ---------------------------------------------------------------------------
# READY.  An installed config only means READY when the artifacts the CURRENT
# Strata needs actually exist.  Every path below comes from the config itself
# and mirrors a check Strata performs:
#   - setup.py start(): cfg["exe"] and every *.gguf arg must exist
#   - serve/server.py:  the tokenizer directory's vocab.json (+ merges/token_type)
#   - setup.py step 6:  the pack's completion markers (index.txt+experts.bin, or
#                       native_experts.txt for a native pack) and its tokenizer
#   - the engine:       the --mtp draft runtime (dense.txt, dense.bin, experts.bin)
# Only file existence is tested - never the tens-of-GB payloads.

def tree_stamp(folder: Path) -> tuple:
    """Every file under `folder` with its size and modified time: equal stamps mean nothing was added, removed or changed."""
    files = []
    try:
        for dirpath, _dirs, names in os.walk(folder):
            for name in names:
                p = os.path.join(dirpath, name)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                files.append((os.path.relpath(p, folder), st.st_size, st.st_mtime_ns))
    except OSError:
        pass
    return (str(folder), tuple(sorted(files)))


# Strata's engine check hashes the engine of every installed version (about 1.4 GB for five versions) and the gguf
# header reader parses a million vocabulary strings: done on every menu refresh this took over two seconds. The results
# are kept while the files they read are unchanged (same names, sizes and modified times).
_ENGINE_CHECKS: dict[tuple, tuple[str | None, str | None]] = {}
_HEADER_CHECKS: dict[tuple, tuple] = {}         # (folder, family, model) -> (folder stamp, HeaderCheck)


def engine_check(exe: str, cfg: dict) -> tuple[str | None, str | None]:
    """(engine path, None) or (None, the problem) for a `component:` engine reference, cached while the component folder is unchanged."""
    try:
        from strata_control import engine_component
    except Exception as exc:
        return None, str(exc)
    try:
        stamp = tree_stamp(engine_component.engine_dir())       # the folder Strata's engine scan reads
    except Exception:
        stamp = None
    key = (exe, cfg.get("backend"), stamp)
    if stamp is not None and key in _ENGINE_CHECKS:
        return _ENGINE_CHECKS[key]
    try:
        result = (engine_component.expand(exe, cfg, full=False), None)
    except Exception as exc:
        result = (None, str(exc))
    if stamp is not None:
        for old in [k for k in _ENGINE_CHECKS if k[2] != stamp]:
            del _ENGINE_CHECKS[old]               # only the current folder state is worth keeping
        _ENGINE_CHECKS[key] = result
    return result


def config_ready(cfg: dict, config_path: Path | None = None) -> tuple[bool, list[str]]:
    if cfg.get("arch") in {d.get("arch") for d in official_families().values() if d.get("arch")}:
        if config_path is None:
            return False, ["Own-engine readiness requires its saved config path"]
        try:
            from strata_control import doctor
            report = doctor.inspect(config_path)
            problems = [f"{p['name']}: {p.get('path') or p.get('reason', 'missing')}"
                        for p in report['components']
                        if p.get('required') and p['status'] in ('missing', 'invalid')]
            return not problems, problems
        except Exception as exc:
            return False, [f"Official component check: {exc}"]
    problems: list[str] = []
    args = list(cfg.get("args") or [])

    exe = cfg.get("exe")
    if not exe:
        problems.append("the config has no \"exe\"")
    elif str(exe).startswith("component:"):
        resolved, error = engine_check(str(exe), cfg)
        if error:
            problems.append(f"Official engine component check: {error}")
        elif not Path(resolved).is_file():
            problems.append(f"the engine is missing: {resolved}")
    elif not Path(exe).is_file():
        problems.append(f"the engine is missing: {exe}")

    pack = arg_value(args, "--pack")
    if not pack:
        problems.append("the config has no --pack path")
    else:
        p = Path(pack)
        if not p.is_dir():
            problems.append(f"the prepared pack is missing: {pack}")
        else:
            q2_ok = (p / "index.txt").is_file() and (p / "experts.bin").is_file()
            native_ok = (p / "native_experts.txt").is_file()
            if not (q2_ok or native_ok):
                problems.append(f"the pack is incomplete: {pack} (no index.txt+experts.bin "
                                "and no native_experts.txt)")
            if not (p / "tokenizer" / "vocab.json").is_file():
                problems.append(f"the pack tokenizer is missing: {p / 'tokenizer' / 'vocab.json'}")

    tpath = cfg.get("tokenizer")
    if tpath:
        t = Path(tpath)
        for f in ("vocab.json", "merges.txt", "token_type.json"):
            if not (t / f).is_file():
                problems.append(f"the tokenizer file is missing: {t / f}")
    else:
        problems.append("the config has no tokenizer path")

    for shard in (a for a in args if str(a).lower().endswith(".gguf")):
        if not Path(shard).is_file():
            problems.append(f"a GGUF shard is missing: {shard}")

    mtp = arg_value(args, "--mtp")
    if mtp:
        m = Path(mtp)
        if not m.is_dir():
            problems.append(f"the MTP draft layer is missing: {mtp}")
        else:
            for f in ("dense.txt", "dense.bin", "experts.bin"):
                if not (m / f).is_file():
                    problems.append(f"a MTP draft file is missing: {m / f}")

    return not problems, problems


def config_context(cfg: dict) -> int | None:
    ctx = arg_value(list(cfg.get("args") or []), "--max-context")
    try:
        return int(ctx) if ctx else None
    except ValueError:
        return None


def config_vision(cfg: dict) -> str:
    """The vision state recorded in a config, for the load-options page:
    Off when there is no vision section, GPU / CPU when the encoder is on
    (the encoder always runs on a device; "Auto" is stored as GPU)."""
    vis = cfg.get("vision")
    if isinstance(vis, dict):
        return "GPU" if vis.get("gpu") else "CPU"
    return "Off"


def config_source_gguf(cfg: dict) -> Path | None:
    """The raw GGUF shards' folder when the source still exists (any *.gguf arg
    present), else None.  The config itself records where the model came from."""
    for shard in (a for a in list(cfg.get("args") or []) if str(a).lower().endswith(".gguf")):
        p = Path(shard)
        if p.parent.is_dir():
            return p.parent
    return None


# ---------------------------------------------------------------------------
# V4 GGUF verification - kept exactly as the working version.  Strata's own
# header-only reader parses metadata + tensor directory; tensor payloads are
# never read during discovery.

# The exact architecture guard compiled into Strata's engine
# (include/strata/artifact/gguf_reader.hpp::check_architecture).
ARCH_REQUIRED = {
    "general.architecture": "qwen4exp",
    "qwen4exp.block_count": 48,
    "qwen4exp.embedding_length": 2560,
    "qwen4exp.attention.head_count": 24,
    "qwen4exp.attention.head_count_kv": 2,
}
ARCH_PRESENCE_ONLY = (
    "qwen4exp.expert_count",
    "qwen4exp.expert_used_count",
)


@dataclass
class HeaderCheck:
    ok: bool
    model: str | None
    architecture: str | None
    expert_count: int | None
    expert_used_count: int | None
    tensor_count: int
    expert_types: dict[str, int]
    reason: str = ""


def _metadata_int(md: dict, key: str) -> int | None:
    v = md.get(key)
    if isinstance(v, bool):
        return None
    return int(v) if isinstance(v, (int, float)) else None


def validate_own_headers(folder: Path, family: str, model: str) -> HeaderCheck:
    """Published own-engine sets: official header readers + pinned sizes.

    This is compatibility discovery, not provenance attestation. Official setup
    still verifies SHA-256 and the backend's pack/smoke checks on Prepare.
    """
    definition = official_families()[family]
    details = official_models(family)[model]
    names = details.get("shards")
    if not isinstance(names, list):
        names = [definition["file"].format(q=model, i=1)]
    pick = getattr(strata_setup, "dsv41_pick", lambda d, n: d / n)
    shards = [pick(folder, n) for n in names]
    arch = definition.get("arch")
    try:
        from strata_control.gguf_preflight import inspect_metadata
        parsed = []
        summary = Counter()
        tensors = 0
        for i, path in enumerate(shards):
            if not path.is_file():
                raise ValueError(f"missing shard: {path.name}")
            pins = definition.get("sha256", {})
            pin = pins.get(path.name)
            if pin is None or path.stat().st_size != pin[0]:
                raise ValueError(f"{path.name}: size does not match the official pinned file")
            report = inspect_metadata(path)
            md = GGUFFile(path).metadata
            if i == 0 and report.get("architecture") != arch:
                raise ValueError(f"Architecture is {report.get('architecture')!r}; {family} requires {arch!r}")
            if report.get("architecture") not in (None, arch):
                raise ValueError(f"{path.name}: inconsistent architecture")
            if len(shards) > 1 and (md.get("split.no") != i or md.get("split.count") != len(shards)):
                raise ValueError(f"{path.name}: inconsistent split metadata")
            parsed.append(md)
            summary.update(report["expert_tensor_types"])
            tensors += report["tensor_count_scanned"]
        if not summary:
            raise ValueError("No routed expert tensors in the published model set")
        md = parsed[0]
        return HeaderCheck(True, model, arch, _metadata_int(md, arch + ".expert_count"),
                           _metadata_int(md, arch + ".expert_used_count"), tensors, dict(summary))
    except (Exception, SystemExit) as exc:
        return HeaderCheck(False, model, arch, None, None, 0, {}, str(exc))


def cached_header_check(folder: Path, family: str, filename_model: str | None) -> HeaderCheck:
    """validate_gguf_headers, read again only when a file in the model folder changed."""
    stamp = tree_stamp(folder)
    key = (str(folder), family, filename_model)
    hit = _HEADER_CHECKS.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    check = validate_gguf_headers(folder, family, filename_model)
    _HEADER_CHECKS[key] = (stamp, check)
    return check


def validate_gguf_headers(folder: Path, family: str, filename_model: str | None) -> HeaderCheck:
    """Validate a candidate using Strata's own GGUF header reader.

    This never scans tensor payload bytes.  It checks:
      - GGUF v3 parseability
      - Strata's exact qwen4exp architecture contract
      - expert metadata presence
      - shard split metadata consistency
      - every shard is long enough for its tensor directory
      - expert tensor quantization, when it directly maps to a Strata model size
    """
    definition = official_families()[family]
    if "models" in definition:
        return validate_own_headers(folder, family, filename_model)
    fam = strata_setup.FAMILIES[family]
    model_for_paths = filename_model or "Q2_0"
    shards = strata_setup.gguf_dir_shards(folder, fam, model_for_paths)

    try:
        parsed = [GGUFFile(p) for p in shards]
    except Exception as e:
        return HeaderCheck(False, None, None, None, None, 0, {}, f"GGUF header: {e}")

    if not parsed:
        return HeaderCheck(False, None, None, None, None, 0, {}, "No GGUF shards found")

    first = parsed[0]
    md = first.metadata
    arch = md.get("general.architecture")
    total_tensors = sum(len(g.tensors) for g in parsed)

    for key, want in ARCH_REQUIRED.items():
        got = md.get(key)
        if got is None:
            return HeaderCheck(False, None, str(arch) if arch else None, None, None,
                               total_tensors, {}, f"Missing metadata: {key}")
        if key == "general.architecture":
            if got != want:
                return HeaderCheck(False, None, str(got), None, None,
                                   total_tensors, {},
                                   f"Architecture is {got!r}; Strata requires {want!r}")
        else:
            try:
                if int(got) != want:
                    return HeaderCheck(False, None, str(arch), None, None,
                                       total_tensors, {},
                                       f"{key} = {got}; Strata requires {want}")
            except Exception:
                return HeaderCheck(False, None, str(arch), None, None,
                                   total_tensors, {}, f"{key} is not numeric")

    for key in ARCH_PRESENCE_ONLY:
        if key not in md:
            return HeaderCheck(False, None, str(arch), None, None,
                               total_tensors, {}, f"Missing metadata: {key}")

    expert_count = _metadata_int(md, "qwen4exp.expert_count")
    expert_used = _metadata_int(md, "qwen4exp.expert_used_count")

    n = len(parsed)
    total_declared = md.get("split.tensors.count")
    if n == 1:
        if int(md.get("split.count", 1)) > 1:
            return HeaderCheck(False, None, str(arch), expert_count, expert_used,
                               len(first.tensors), {},
                               f"GGUF says split.count={md.get('split.count')} but only one shard was resolved")
    else:
        for i, g in enumerate(parsed):
            gmd = g.metadata
            if gmd.get("split.count") != n or gmd.get("split.no") != i:
                return HeaderCheck(False, None, str(arch), expert_count, expert_used,
                                   total_tensors, {},
                                   f"Shard {i + 1}/{n} has inconsistent split.count / split.no")
            if total_declared is not None and gmd.get("split.tensors.count") != total_declared:
                return HeaderCheck(False, None, str(arch), expert_count, expert_used,
                                   total_tensors, {},
                                   f"Shard {i + 1}/{n} has inconsistent split.tensors.count")
        if total_declared is not None and total_tensors != int(total_declared):
            return HeaderCheck(False, None, str(arch), expert_count, expert_used,
                               total_tensors, {},
                               f"Shards contain {total_tensors} tensors; metadata declares {total_declared}")

    for p, g in zip(shards, parsed):
        if not g.tensors:
            # a metadata-only shard (Unsloth v3.1's first shard: 0 tensors) ends with its header; the aligned data start
            # past it is not file content, so there is nothing to check beyond the header that was just read
            continue
        try:
            need = g.data_start + max(
                (t.offset + (t.expected_bytes() or 0) for t in g.tensors),
                default=0,
            )
            have = p.stat().st_size
        except Exception as e:
            return HeaderCheck(False, None, str(arch), expert_count, expert_used,
                               total_tensors, {}, f"Shard size check failed: {e}")
        if have < need:
            return HeaderCheck(False, None, str(arch), expert_count, expert_used,
                               total_tensors, {},
                               f"{p.name} is truncated: {have:,} bytes, needs at least {need:,}")

    # Routed expert encodings actually present, and the ones that are also
    # current setup.py model keys (the strongest evidence short of a filename).
    expert_types = Counter()
    for g in parsed:
        for t in g.tensors:
            if t.name.startswith("blk.") and t.name.endswith("_exps.weight"):
                expert_types[t.type_name] += 1

    detected_model = filename_model
    recognized = Counter({
        typ: count for typ, count in expert_types.items()
        if typ in strata_setup.MODELS
    })
    if detected_model is None and recognized:
        dominant_type, _ = recognized.most_common(1)[0]
        detected_model = dominant_type

    if not expert_types:
        return HeaderCheck(
            False, detected_model, str(arch), expert_count, expert_used,
            total_tensors, {},
            "Architecture metadata matches, but no routed *_exps.weight tensors were found",
        )

    return HeaderCheck(
        True,
        detected_model or filename_model,
        str(arch),
        expert_count,
        expert_used,
        total_tensors,
        dict(expert_types),
        "",
    )


# ---------------------------------------------------------------------------
# model discovery

@dataclass
class Item:
    kind: str                  # profile | config | gguf
    title: str
    status: str                # READY | PREPARE | UNSUPPORTED | BROKEN
    path: Path                 # (a profile: the run config the TUI writes for it in the state folder)
    cfg: dict | None = None
    family: str | None = None
    model: str | None = None
    variant: str | None = None
    context: int | None = None
    reason: str = ""
    first_gguf: Path | None = None
    prepare_dir: Path | None = None   # the folder to hand setup.py as --gguf-dir
    profile_path: Path | None = None  # your own profile file (kind "profile")
    profile: dict | None = None


def config_identity(path: Path) -> tuple[str | None, str | None, str | None, int | None]:
    """(family, model, variant, context) of a strata-*.json config: the official setup.py's own
    read-back, completed with manager-models.json for a custom build official setup cannot name
    (its stem ends in a variant label)."""
    try:
        c = manager_identity.reconcile(path.name, strata_setup.choices_from_config(path))
        if not c.get('family') or not c.get('model'):
            # Some installer versions uppercase a mixed-case catalog key (Gyro-S)
            # and fail their own lookup. Match only an exact official config tag.
            for family, definition in official_families().items():
                for model in official_models(family):
                    tag = 'strata-' + definition.get('tag', '') + model
                    if path.stem.casefold() == tag.casefold():
                        c['family'], c['model'] = family, model
        return c.get("family"), c.get("model"), c.get("variant"), c.get("context")
    except Exception:
        return None, None, None, None


def official_families() -> dict:
    """All installer routes, not only Flash-Next's packed GGUF families."""
    return {**getattr(strata_setup, "FAMILIES", {}),
            **getattr(strata_setup, "OWN_PATH_FAMILIES", {}),
            **getattr(strata_setup, "MULTI_FILE_FAMILIES", {})}


def official_models(family: str) -> dict:
    definition = official_families().get(family, {})
    if "models" in definition:
        return definition["models"]
    return {m: d for m, d in strata_setup.MODELS.items()
            if family in d.get("families", ("qwen", "swift"))}


def official_file_identity(first: Path) -> tuple[str, str] | None:
    """Only published base-model names; Engram/drafters are not model choices."""
    for family, definition in official_families().items():
        if definition.get("ready"):
            continue
        for model, details in official_models(family).items():
            shards = details.get("shards")
            if isinstance(shards, list):
                names = [shards[0]] if shards else []
                names += [getattr(strata_setup, "DSV41_LEGACY_NAMES", {}).get(n) for n in names[:]]
            elif "file" in definition:
                names = [definition["file"].format(q=model, i=1) if "models" in definition
                         else strata_setup.model_file(definition, model, 1)]
            else:
                names = []
            if first.name in names:
                return family, model
    return None


def family_title(family: str | None) -> str:
    return official_families().get(family, {}).get("title", family or "Unknown")


def config_title(cfg: dict, family, model, variant, context) -> str:
    title = f"{family_title(family)} {model}"
    if variant:
        title += f" · {variant}"
    if context:
        title += f"  ·  {context // 1024}K"
    return title


def installed_configs(conf_root: Path | None = None) -> list[Item]:
    """Installed strata-*.json configs with a REAL READY check.  A config whose
    prepared artifacts are gone is PREPARE when the source GGUF still exists
    (Enter re-runs the current setup.py) and BROKEN when it does not."""
    items = []
    conf_root = conf_root or ROOT
    for p in sorted(conf_root.glob("strata-*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            cfg = read_json(p)
            # Newer official releases retire model families without deleting their configs.
            # Check this before identity/readiness: missing packs must not mask retirement.
            try:
                from strata_control import retired
            except ImportError:
                retired = None  # Older Strata releases may still support these models.
            if retired is not None and retired.config_file_reason(p):
                items.append(Item("config", cfg.get("model_name") or p.stem, "UNSUPPORTED", p,
                                  cfg=cfg, reason="DeepSeek - no longer supported by this version of Strata. "
                                  "Config and model files are left unchanged."))
                continue
            family, model, variant, context = config_identity(p)
            if not family or not model:
                items.append(Item("config", cfg.get("model_name") or p.stem, "BROKEN", p,
                                  cfg=cfg, reason=f"Config did not map to a supported setup.py model"))
                continue
            context = context or config_context(cfg)
            title = config_title(cfg, family, model, variant, context)

            ready, problems = config_ready(cfg, p)
            if ready:
                items.append(Item("config", title, "READY", p, cfg=cfg,
                                  family=family, model=model, variant=variant, context=context,
                                  reason=f"{p.name} · port {cfg_port(cfg)}"))
                continue

            source = config_source_gguf(cfg)
            if official_families().get(family, {}).get('ready'):
                repo_name = official_models(family)[model].get('repo', '').replace('/', '--')
                raw_pack = arg_value(list(cfg.get('args') or []), '--pack')
                if repo_name and raw_pack:
                    source = next((p.parent for p in Path(raw_pack).parents
                                   if p.name == repo_name and p.parent.is_dir()), source)
            if source is not None:
                # One clear PREPARE row: re-running the CURRENT setup.py rebuilds
                # exactly what is missing, keeping the config's identity (variant!).
                items.append(Item("config", title, "PREPARE", p, cfg=cfg,
                                  family=family, model=model, variant=variant, context=context,
                                  prepare_dir=source,
                                  reason="Prepared pack is incomplete; the source GGUF still exists - "
                                         "Enter re-runs the current Strata setup. " + "; ".join(problems)))
            else:
                items.append(Item("config", title, "BROKEN", p, cfg=cfg,
                                  family=family, model=model, variant=variant, context=context,
                                  reason="Prepared pack is incomplete; source GGUF not found. " + "; ".join(problems)))
        except Exception as e:
            items.append(Item("config", p.name, "BROKEN", p, reason=str(e)))
    return items


def setup_variants_supported() -> bool:
    """The custom --variant builds setup.py used to offer are gone from official Strata; the variant
    knowledge now lives entirely outside it (manager-models.json / manager_identity).  Kept as a named
    check so a NEW official setup.py that removes --variant never breaks this launcher: variants keep
    working from the external metadata instead."""
    return True


def quant_from_name(name: str) -> str | None:
    m = strata_setup.GGUF_QUANT.search(name)
    return m.group(1).upper() if m else None


def infer_family(folder: Path, first: Path, model: str) -> str | None:
    identity = official_file_identity(first)
    if identity:
        return identity[0]
    allowed = tuple(strata_setup.MODELS.get(model, {}).get("families", ("qwen", "swift")))
    hay = (folder.name + " " + first.name).lower()

    if len(allowed) == 1:
        return allowed[0]
    if "swift" in hay and "swift" in allowed:
        return "swift"
    if "coder" in hay and "coder" in allowed:
        return "coder"
    if "unsloth" in hay and "unsloth" in allowed:
        return "unsloth"
    if model == "UD-Q4_K_XL" and "unsloth" in allowed:
        return "unsloth"
    if model == "IQ1_M" and "coder" in allowed:
        return "coder"
    if "qwen" in allowed:
        return "qwen"
    return allowed[0] if allowed else None


def variant_hint(folder: Path, first: Path, family: str, model: str) -> str | None:
    """A custom GGUF folder's own label, read from its name (external logic: the variant knowledge
    that used to require a patched setup.py).  None for the exact published name."""
    fam = strata_setup.FAMILIES[family]
    try:
        canonical = strata_setup.model_file(fam, model, 1)
    except Exception:
        canonical = ""
    if first.name == canonical:
        return None

    low = (folder.name + " " + first.name).lower()
    for known in ("abliterated", "uncensored"):
        if known in low:
            return known

    simple = re.sub(r"[^a-z0-9_-]+", "-", folder.name.lower()).strip("-_")
    for token in (model.lower(), model.lower().replace("_", "-")):
        simple = simple.replace(token, "").strip("-_")
    return simple[:40] if simple else "custom"


AUX_MODEL_DIRS = {
    "mtp", "packs", "pack", "tokenizer", "tokenizers", "cache", "caches",
    "draft", "drafts", "engine", "engines", "mmproj", "vision", "tmp", "temp"
}


def top_level_model_folders(root: Path) -> list[Path]:
    if not root.exists():
        return []
    folders = [root]
    try:
        folders.extend(sorted(
            (p for p in root.iterdir()
             if p.is_dir()
             and p.name.lower() not in AUX_MODEL_DIRS
             and not p.name.startswith(".")),
            key=lambda p: p.name.lower()
        ))
    except OSError:
        pass
    return folders


def gguf_first_files(folder: Path) -> list[Path]:
    try:
        files = []
        for p in folder.glob("*.gguf"):
            low = p.name.lower()
            if "mmproj" in low:
                continue
            m = strata_setup.SHARD_NAME.search(p.name)
            if not m or m.group(1) == "00001":
                files.append(p)
        return sorted(files)
    except OSError:
        return []


def gguf_items(root: Path, covered_keys: set[tuple]) -> tuple[list[Item], list[Item]]:
    """Raw GGUF discovery with the V4 verification.  A raw GGUF is hidden only
    for an identity that is HEALTHY (READY) or already repairable (PREPARE):
    a BROKEN config must not suppress its own recovery candidate."""
    supported = []
    unsupported = []

    for folder in top_level_model_folders(root):
        for first in gguf_first_files(folder):
            identity = official_file_identity(first)
            auxiliary_family = next((f for f, d in official_families().items()
                                     if any(first.name in (n, getattr(strata_setup, 'DSV41_LEGACY_NAMES', {}).get(n))
                                            for md in d.get('models', {}).values() for n in md.get('shared', []))), None)
            if auxiliary_family and not identity:
                unsupported.append(Item('auxiliary', first.name, 'AUXILIARY', folder,
                                        family=auxiliary_family, first_gguf=first,
                                        reason=f'Official shared artifact for {family_title(auxiliary_family)}; not a base model. '
                                               'Strata resolves it during preparation.'))
                continue
            filename_model = identity[1] if identity else quant_from_name(first.name)
            family_guess_model = filename_model if filename_model in strata_setup.MODELS else "Q2_0"
            family = identity[0] if identity else infer_family(folder, first, family_guess_model)
            if not family or family not in official_families():
                unsupported.append(Item(
                    "gguf", first.name, "UNSUPPORTED", folder,
                    reason="Cannot identify a supported Strata family",
                    first_gguf=first, model=filename_model
                ))
                continue

            check = cached_header_check(folder, family, filename_model)
            if not check.ok:
                unsupported.append(Item(
                    "gguf", first.name, "UNSUPPORTED", folder,
                    reason=check.reason,
                    first_gguf=first, model=check.model or filename_model, family=family
                ))
                continue

            model = check.model
            if not model or model not in official_models(family):
                unsupported.append(Item(
                    "gguf", first.name, "UNSUPPORTED", folder,
                    reason=f"Header is valid qwen4exp, but quant/model {model or '?'} is not supported "
                           "by this Strata setup.py",
                    first_gguf=first, model=model, family=family
                ))
                continue

            allowed = (family,) if "models" in official_families()[family] else tuple(
                strata_setup.MODELS[model].get("families", ("qwen", "swift")))
            if family not in allowed:
                unsupported.append(Item(
                    "gguf", first.name, "UNSUPPORTED", folder,
                    reason=f"Header is compatible, but {family} / {model} is not a supported setup.py combination",
                    first_gguf=first, family=family, model=model
                ))
                continue

            var = None if "models" in official_families()[family] else variant_hint(folder, first, family, model)
            if (family, model, var) in covered_keys:
                continue

            title = f"{family_title(family)} {model}"
            if var:
                title += f" · {var}"

            expert_summary = ", ".join(f"{k}:{v}" for k, v in sorted(check.expert_types.items()))
            reason = (
                f"GGUF verified: arch={check.architecture}, tensors={check.tensor_count}, "
                f"experts={check.expert_count}, expert types={expert_summary}"
            )

            if family in getattr(strata_setup, 'MULTI_FILE_FAMILIES', {}):
                reason = f'Native preparation required ({check.architecture}); SHA-256 verification and pack check pending.'
            supported.append(Item(
                "gguf", title, "PREPARE", folder,
                family=family, model=model, variant=var,
                first_gguf=first, reason=reason
            ))

    return supported, unsupported


def ready_pack_items(root: Path, covered_keys: set[tuple]) -> list[Item]:
    """Catalog-defined non-GGUF inputs (NVFP4/QAD); no recursive weight scan."""
    items = []
    for family, definition in official_families().items():
        if not definition.get('ready'):
            continue
        for model in official_models(family):
            if (family, model, None) in covered_keys:
                continue
            files = strata_setup.ready_needed(model, root)
            paths = [(strata_setup.ready_where(root, f), f) for f in files]
            prepared = strata_setup.prepared_done(model, root) if strata_setup.MODELS[model].get('prepare') else False
            if not prepared and not any(p.is_file() for p, _ in paths):
                continue
            missing = [p.name for p, f in paths if not p.is_file() or p.stat().st_size != f[4]]
            reason = ('Official local pack inputs; ' +
                      (f'{len(missing)} missing/incomplete file(s); setup may download required files: ' + ', '.join(missing[:3])
                       if missing else 'files present; official setup still verifies hashes and prepares the config'))
            items.append(Item('pack', f'{family_title(family)} {model}', 'PREPARE', root,
                              family=family, model=model, reason=reason))
    return items


def all_items(model_root: Path, show_unsupported: bool, conf_root: Path | None = None) -> tuple[list[Item], int]:
    configs = installed_configs(conf_root)
    covered = {
        (x.family, x.model, x.variant)
        for x in configs
        if x.status in ("READY", "PREPARE") and x.family and x.model
    }
    supported, unsupported = gguf_items(model_root, covered)
    # Installed configs are internal model records, never separate user entries.
    models = [x for x in configs if x.status != "UNSUPPORTED"]
    seen = set()
    unique_models = []
    for item in models:
        identity = (item.family, item.model, item.variant)
        if identity in seen:
            continue
        seen.add(identity)
        unique_models.append(item)
    items = profile_items() + unique_models + supported + ready_pack_items(model_root, covered)
    if show_unsupported:
        items += unsupported
    return items, len(unsupported)


# ---------------------------------------------------------------------------
# prepare / run

def normal_python() -> str:
    p = Path(sys.executable)
    if os.name == "nt" and p.name.lower() == "pythonw.exe":
        q = p.with_name("python.exe")
        if q.exists():
            return str(q)
    return str(p)


def prepare_command(item: Item) -> list[str]:
    """The CURRENT official Strata setup.py's own prepare workflow, not a reimplementation.  A custom
    build (variant) goes through the external manager_identity helper instead: official setup writes
    the canonical names, the helper converts the result into the variant's own config + pack and
    restores the canonical install - setup.py is never patched, nothing is duplicated."""
    gguf_dir = item.prepare_dir or item.path
    if official_families().get(item.family, {}).get('ready'):
        return [normal_python(), str(ROOT / 'setup.py'),
                '--family', item.family, '--model', item.model,
                '--models-dir', str(gguf_dir),
                *(['--context', str(item.context)] if item.context else []),
                '--no-start', '--yes']
    if "models" in official_families().get(item.family, {}):
        # Own-engine installers own their defaults and integrity/pack recipe.
        # Never force the Flash-Next 64K or variant wrapper onto another backend.
        raw_pack = arg_value(list((item.cfg or {}).get('args') or []), '--pack')
        data_dir = Path(raw_pack).parent.parent if raw_pack else None
        return [normal_python(), str(ROOT / "setup.py"),
                "--family", item.family, "--model", item.model,
                "--gguf-dir", str(gguf_dir),
                *(["--data-dir", str(data_dir)] if data_dir else []),
                *(["--context", str(item.context)] if item.context else []),
                "--no-start", "--yes"]
    ctx = item.context or DEFAULT_CONTEXT
    contexts = list(getattr(strata_setup, "CONTEXTS", [DEFAULT_CONTEXT]))
    if 65536 in contexts:
        ctx = 65536
    elif ctx not in contexts and contexts:
        ctx = contexts[0]

    if item.variant:
        return [
            normal_python(), str(TUI_DIR / "manager_identity.py"), "--prepare",
            "--root", str(ROOT),
            "--family", item.family,
            "--model", item.model,
            "--gguf-dir", str(gguf_dir),
            "--context", str(ctx),
            "--variant", item.variant,
            "--log", str(LOG_FILE),
        ]
    return [
        normal_python(), str(ROOT / "setup.py"),
        "--family", item.family,
        "--model", item.model,
        "--gguf-dir", str(gguf_dir),
        "--context", str(ctx),
        "--no-start",
        "--yes",
    ]


def setup_install_dir() -> Path:
    """Where Strata's own launcher points setup (STRATA_INSTALL_DIR): its catalog's install root (strata_cli/launch/catalog.py
    install_root), which for a source checkout is the checkout itself. ROOT when that cannot be read."""
    try:
        from strata_cli.launch.catalog import install_root
        return Path(install_root(None, ROOT))
    except Exception:  # noqa: BLE001 - an older checkout without the launcher: setup's own home is ROOT
        return ROOT


def setup_env(cmd: list) -> dict | None:
    """The environment of a setup.py run, the way Strata's launcher runs it (strata_cli/launch/runner.py): installer mode
    STRATA_CONTROL_INSTALL=1, so setup only prepares the model - no Python packages, no engine download or build; the run
    config names "component:strata-engine" (the components folder's engine). None (inherit) for any command that is not
    this checkout's setup.py."""
    try:
        is_setup = len(cmd) > 1 and Path(cmd[1]).resolve() == (ROOT / "setup.py").resolve()
    except OSError:
        is_setup = False
    if not is_setup:
        return None
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONNOUSERSITE="1",
               STRATA_CONTROL_INSTALL="1", STRATA_INSTALL_DIR=str(setup_install_dir()),
               STRATA_COMPONENTS_DIR=str(COMPONENTS_DIR))
    env.pop("STRATA_NO_ACQUIRE", None)      # preparing is the explicit step that may download model files
    env.pop("STRATA_NEED_ENGINE", None)     # (as the launcher: a model can be prepared before its engine is installed)
    return env


def _spawn_setup(cmd: list, header: str) -> subprocess.Popen | None:
    """Run the current setup.py with output appended to the shared log (in Strata's installer mode, see setup_env)."""
    env = setup_env(cmd)
    log = open(LOG_FILE, "a", encoding="utf-8", errors="replace")
    log.write(f"\n\n--- {header} {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
    log.write(" ".join(f'"{x}"' if " " in x else x for x in cmd) + "\n")
    if env is not None:
        log.write(f"(installer mode: STRATA_CONTROL_INSTALL=1, STRATA_INSTALL_DIR={env['STRATA_INSTALL_DIR']})\n")
    log.write("\n")
    log.flush()
    try:
        process = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT, env=env)
    except Exception as e:
        log.write(f"{header} failed to start: {e}\n")
        log.close()
        return None
    log.close()
    return process


def prepare(item: Item) -> subprocess.Popen | None:
    """Start setup.py for this model.  Reuses the stored family/model/variant/
    context; the logs page shows the real command and output."""
    if item.status != "PREPARE" or not (item.family and item.model):
        return None
    return _spawn_setup(prepare_command(item), f"PREPARE {item.title}")


def runtime_load() -> dict | None:
    try:
        return read_json(RUNTIME_FILE)
    except Exception:
        return None


def runtime_save(data: dict):
    try:
        RUNTIME_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except Exception:
        pass


def runtime_clear():
    try:
        RUNTIME_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def maintain_files():
    """Bound companion logs and disposable drafts without touching models or profiles."""
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
            LOG_FILE.replace(LOG_FILE.with_suffix('.log.1'))
        drafts = STATE_DIR / 'model-drafts'
        if drafts.is_dir():
            cutoff = time.time() - 30 * 86400
            active = (runtime_load() or {}).get('profile')
            for path in drafts.iterdir():
                if active and path.resolve() == Path(active).resolve():
                    continue
                if path.is_file() and path.suffix in ('.json', '.bak') and path.stat().st_mtime < cutoff:
                    path.unlink()
    except OSError:
        pass


def append_log(message: str):
    try:
        maintain_files()
        with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as f:
            f.write(message.rstrip() + "\n")
    except OSError:
        pass


def start_item(item: Item) -> tuple[subprocess.Popen, int] | None:
    if item.kind not in ("config", "profile") or item.status != "READY" or not item.cfg:
        append_log("This model is not ready. Prepare it first.")
        return None

    port = cfg_port(item.cfg)
    h = health(port)
    if h:
        append_log(f"Strata is already running on {port}: {h.get('model', 'unknown')}")
        return None
    if port_open(port):
        append_log(f"Port {port} is occupied by another program. Nothing was changed.")
        return None

    log = open(LOG_FILE, "a", encoding="utf-8", errors="replace")
    log.write(f"\n\n--- START {time.strftime('%Y-%m-%d %H:%M:%S')} {item.path.name} ---\n")
    log.flush()

    cmd = [
        normal_python(),
        str(ROOT / "serve" / "server.py"),
        "--engine", "strata",
        "--config", str(item.path),
        "--port", str(port),
    ]

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    kwargs = dict(cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT, env=env)
    if item.kind == "profile":
        # your profile is the configuration: no saved Strata tuning is put on top (server.py apply_saved_tuning)
        env["STRATA_NO_PRESET"] = "1"

    kwargs["stdin"] = subprocess.DEVNULL
    if os.name == "nt":
        # The way Strata's own launcher starts its server (strata_control/runtime.py): no console at all. A hidden console
        # (CREATE_NEW_CONSOLE + SW_HIDE, used here before) measured ~37% slower decode on 2026-11-06 with the same engine
        # options and environment: TUI 79.0 vs Strata Terminal 117.6-126.1 tok/s on the same 2169-token first prompt.
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True

    try:
        p = subprocess.Popen(cmd, **kwargs)
    except Exception as e:
        log.close()
        append_log(f"Start failed: {e}")
        return None
    finally:
        try:
            log.close()
        except Exception:
            pass

    try:
        from strata_control import procs
        identity = procs.identify(p.pid)
    except Exception:
        identity = None
    runtime_save({
        "pid": p.pid,
        "process_token": identity.token if identity else None,
        "process_cmd": list(identity.cmd) if identity else None,
        "port": port,
        "config": str(item.path),
        "model_name": item.cfg.get("model_name") or item.path.stem,
        "profile": str(item.profile_path) if item.profile_path else None,
        "engine_log": item.cfg.get("log"),
    })

    append_log(f"Starting {item.cfg.get('model_name', item.path.stem)} on :{port}")
    return p, port


def stop_owned():
    rt = runtime_load()
    if not rt:
        append_log("Nothing stopped: current Strata was not started by this TUI.")
        return

    pid = int(rt.get("pid", 0) or 0)
    port = int(rt.get("port", 8080) or 8080)
    expected = rt.get("model_name")
    token, command = rt.get('process_token'), rt.get('process_cmd')
    try:
        from strata_control import procs
        same = bool(token and command and procs.is_same(pid, token, command))
    except Exception:
        same = False
    if not same:
        append_log('Nothing stopped: TUI process identity is absent or stale; '
                   'a server owned by official Strata is left running. Use its owner to stop it.')
        runtime_clear()
        return
    h = health(port)

    if h and expected and h.get("model") not in (expected, None):
        append_log(f"Safety stop: :{port} is now {h.get('model')}; left it running.")
        runtime_clear()
        return

    if not h and not port_open(port):
        runtime_clear()
        append_log("Recorded Strata was already stopped.")
        return

    append_log(f"Stopping {expected or 'Strata'}…")
    try:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=12, creationflags=flags
            )
            time.sleep(1.5)
            if health(port) and procs.is_same(pid, token, command):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=12, creationflags=flags
                )
        else:
            os.killpg(pid, signal.SIGTERM)
            time.sleep(1.5)
            if health(port) and procs.is_same(pid, token, command):
                os.killpg(pid, signal.SIGKILL)

        runtime_clear()
        append_log(f"Stopped {expected or 'Strata'}.")
    except Exception as e:
        append_log(f"Stop failed: {e}")


def stop_in_background() -> threading.Thread:
    append_log(f"\n--- STOP REQUEST {time.strftime('%Y-%m-%d %H:%M:%S')} ---")

    def worker():
        stop_owned()

    thread = threading.Thread(target=worker, name="strata-stop", daemon=True)
    thread.start()
    return thread


# ---------------------------------------------------------------------------
# operation log page - the automatic destination of Prepare / Start / Stop.
# It clears ONCE on entry (no main-menu ghosting), then appends new output
# while a process is active and stops updating once the operation finishes.

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class LogView:
    """Tails several files at once, remembering each file's position, so the
    page only repaints when there actually is new output."""

    def __init__(self, sources, max_lines=600):
        self.sources = [Path(s) for s in sources]
        self.pos = {}
        self.partial = {}
        for s in self.sources:
            try:
                self.pos[s] = s.stat().st_size
            except OSError:
                self.pos[s] = 0
        self.lines: deque[str] = deque(maxlen=max_lines)
        self.line_count = 0

    def read(self) -> list[str]:
        """Return complete new lines, retaining any unfinished line for the next read."""
        new = []
        for s in self.sources:
            try:
                size = s.stat().st_size
            except OSError:
                continue
            start = self.pos.get(s, 0)
            if size < start:
                start = 0                      # the file was replaced or truncated
                self.partial.pop(s, None)
            if size <= start:
                continue
            try:
                with open(s, "rb") as f:
                    f.seek(start)
                    raw = f.read(size - start)
            except OSError:
                continue
            self.pos[s] = start + len(raw)
            complete = (self.partial.get(s, b"") + raw).split(b"\n")
            self.partial[s] = complete.pop()
            for data in complete:
                line = ANSI_RE.sub("", data.decode("utf-8", errors="replace")).rstrip()
                line = "".join(c for c in line if c.isprintable() or c == "\t").expandtabs(4)
                if line:
                    self.note(line)
                    new.append(line)
        return new

    def note(self, text: str):
        """Append one visible line and keep its position stable as old lines age out."""
        self.lines.append(text)
        self.line_count += 1


def clip_line(s: str, width: int) -> str:
    if width <= 8:
        return s[:width]
    return s if len(s) <= width else s[:width - 1] + "…"


def _short(s, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


def _pad(s: str, width: int) -> str:
    """Pad a possibly-ANSI row to the full width so a shorter frame can never
    leave ghosting from an earlier, longer one."""
    return s + " " * max(0, width - len(ANSI_RE.sub("", s)))


# (kind, label, port) -> status-bar color
STATUS_STYLE = {
    "LOADING": YELLOW,
    "RUNNING": GREEN,
    "PREPARING": CYAN,
    "STOPPING": YELLOW,
    "STOPPED": GREEN,
    "PREPARED": GREEN,
    "ERROR": RED,
    "DONE": GREEN,
}


def _status_text(state, spinner: str | None, width: int) -> str:
    """The plain status-bar text: LOADING/RUNNING/PREPARING/STOPPING/...
    `state` is (kind, label, port, extra) - extra carries e.g. "64K" or
    "64K · Vision Off" on the LOADING / PREPARING rows."""
    kind, label, port, extra = state
    label = _short(label, 48)
    extra = _short(extra, 32) if extra else ""
    spin = f" · {spinner}" if spinner else ""
    if kind == "LOADING":
        where = f" · {extra}" if extra else (f" · :{port}" if port else "")
        return f"LOADING · {label}{where}{spin}"
    if kind == "RUNNING":
        return f"RUNNING · {label} · :{port} · READY"
    if kind == "PREPARING":
        where = f" · {extra}" if extra else ""
        return f"PREPARING · {label}{where}{spin}"
    if kind == "STOPPING":
        return f"STOPPING · {label}{spin}"
    if kind == "STOPPED":
        return f"STOPPED · {label}"
    if kind == "PREPARED":
        return f"PREPARED · {label}"
    if kind == "DONE":
        return f"DONE · {label}"
    return f"ERROR · {_short(label, width - 8)}"


def _finish_record(state) -> str | None:
    """One short line recorded in the log when an operation changes state."""
    kind, label, port, _extra = state
    if kind == "RUNNING":
        return f"ready: http://127.0.0.1:{port}/v1"
    if kind == "PREPARED":
        return "prepare finished."
    if kind == "STOPPED":
        return "stopped."
    if kind == "ERROR":
        return f"error: {label}"
    return f"{kind.lower()}: {label}"


def build_log_frame(state, lines, tick: int, busy: bool, hint: str | None,
                    running: bool) -> str:
    """One log-page frame:
      row 1  status bar (fixed, always on top)
      row 2  dim separator
      row 3  (busy only) one dim note, e.g. the long-prepare hint
      ...    log tail, auto-scrolled to the newest output
      last   one dim key-hint line (C / M greyed out when not running)
    """
    width = max(60, min(150, shutil.get_terminal_size((120, 40)).columns - 2))
    rows = max(12, shutil.get_terminal_size((120, 40)).lines - 1)
    kind, label, _port, _extra = state

    spinner = SPINNER[tick % len(SPINNER)] if busy else None
    color = STATUS_STYLE.get(kind, "")
    out = [_pad(color + BOLD + _status_text(state, spinner, width) + RESET, width),
           _pad(DIM + "─" * width + RESET, width)]
    if hint and busy:
        out.append(_pad(GRAY + "  " + hint + RESET, width))

    log_rows = rows - len(out) - 2            # minus the blank row and the keys line
    visible = list(lines)[-max(log_rows, 1):]
    if visible:
        out.extend(_pad(clip_line(line, width), width) for line in visible)
    elif kind == "ERROR" and label:
        out.append(DIM + "  " + _short(label, width) + RESET)
    else:
        out.append(DIM + "(no output yet)" + RESET)

    keys = "[B/Esc] Back   [R] Refresh   "
    keys += (
        "[C] Chat   [M] Monitor"
        if running else
        GRAY + "[C] Chat   [M] Monitor" + RESET
    )
    out += ["", _pad(DIM + keys + RESET, width)]
    return "\n".join(out) + "\n"


def paint_log_rows(rows: list[str], previous: list[str] | None) -> None:
    """Update only changed rows of the pinned log page."""
    if previous is None:
        request_clear()
        paint("\n".join(rows) + "\n")
        return
    changes = [f"\x1b[{index};1H{row}\x1b[K"
               for index, (before, row) in enumerate(zip(previous, rows), 1) if before != row]
    if changes:
        sys.stdout.write("".join(changes) + f"\x1b[{len(rows) + 1};1H")
        sys.stdout.flush()


def log_page(kind: str, label: str = "", port=None, extra: str = "",
             sources=(LOG_FILE,), active=None, finished=None,
             record_finished: bool = True, banner: str | None = None,
             hint: str | None = None, scroll: bool = False, header=()):
    """Operation log page: fixed status bar on top, log tail in the middle,
    one dim key hint at the bottom.

    `state` is (kind, label, port, extra); kind is one of LOADING / RUNNING /
    PREPARING / STOPPING / STOPPED / PREPARED / ERROR / DONE.  While `active`
    (a callable) is True the status bar shows a spinner.  When nothing new has
    arrived, only the one status line is repainted (no whole-terminal redraw);
    new log text repaints the full page.  `finished()` returns the ending
    state, or None to keep waiting (e.g. a setup phase handing over to serve).
    `banner` is shown once in the log when the state turns RUNNING; `hint` is
    one dim line shown while active.  B / Esc returns; C / M open Chat /
    Monitor once the model is RUNNING. With scroll enabled, a browsable log
    viewport follows new lines beneath a fixed header, including after startup.
    """
    request_clear()
    view = LogView(sources, max_lines=4000 if scroll else 600)
    state = (kind, label, port, extra)
    width = max(60, min(150, shutil.get_terminal_size((120, 40)).columns - 2))
    tick = 0
    last_frame = None
    last_state = None
    last_lines = None
    last_spinner = None
    force = True
    banner_done = False
    pinned_rows = None
    last_size = None
    last_metrics = ""
    top_line = None

    while True:
        if active is not None and not active():
            end = finished() if callable(finished) else finished
            if end:
                if isinstance(end, str):
                    end = ("DONE", str(end), None)
                else:
                    end = tuple(end)
                state = (end + (None,) * 4)[:4]
                if record_finished:
                    rec = _finish_record(state)
                    if rec:
                        append_log(rec)
                active = None                        # a final state: done
            # else: a phase ended but the operation continues (setup -> serve)

        new_lines = view.read()
        if state[0] == "RUNNING" and banner and not banner_done:
            view.note(banner)
            new_lines.append(banner)
            banner_done = True
        tick += 1
        busy = active is not None
        spinner = SPINNER[tick % len(SPINNER)] if busy else None
        lines_snap = list(view.lines) if not scroll else None

        if scroll:
            size = shutil.get_terminal_size((120, 40))
            live = LIVE.get() if state[0] == "RUNNING" and LIVE is not None else None
            metrics = live[2] if live and live[0] == state[2] else ""
            if force or size != last_size or new_lines or state != last_state or metrics != last_metrics:
                columns = max(1, size.columns - 1)
                height = max(1, size.lines - 1)
                color = STATUS_STYLE.get(state[0], "")
                head = [BOLD + "STRATA" + RESET, color + _status_text(state, None, columns) + RESET,
                        "  " + CYAN + metrics + RESET if metrics else "",
                        *header, DIM + "─" * columns + RESET][:max(0, height - 3)]
                capacity = max(1, height - len(head) - 2)
                oldest = view.line_count - len(view.lines)
                tail = max(oldest, view.line_count - capacity)
                start = tail if top_line is None else max(oldest, min(top_line, tail))
                visible = list(view.lines)[start - oldest:start - oldest + capacity]
                if not visible:
                    visible = [DIM + "(no log output yet)" + RESET]
                follow = "[End] Follow latest" if top_line is not None else "Following latest"
                foot = [DIM + "[↑/↓] Scroll  [PgUp/PgDn] Page  [Esc] Back" + RESET,
                        DIM + f"{follow}   [C] Chat   [M] Monitor" + RESET]
                rows = [cell_clip(line, columns) for line in
                        (head + visible + [""] * (capacity - len(visible)) + foot)[:height]]
                paint_log_rows(rows, pinned_rows if size == last_size else None)
                pinned_rows = rows
                last_size, last_state, force = size, state, False
                last_metrics = metrics
        elif busy and not new_lines and not force and state == last_state and lines_snap == last_lines:
            # only the spinner moves: rewrite just the one status line
            if spinner != last_spinner:
                color = STATUS_STYLE.get(state[0], "")
                row = _pad(color + BOLD + _status_text(state, spinner, width) + RESET, width)
                sys.stdout.write("\x1b[1;1H" + row + "\x1b[K")
                sys.stdout.flush()
                last_spinner = spinner
        else:
            frame = build_log_frame(
                state, lines_snap, tick, busy,
                hint=hint if busy else None,
                running=(state[0] == "RUNNING"),
            )
            if force or frame != last_frame:
                paint(frame)
                last_frame = frame
                last_state = state
                last_lines = lines_snap
                last_spinner = spinner
                force = False

        timeout = (0.5 if scroll else SPINNER_SECONDS) if busy or (scroll and state[0] == "RUNNING") else None
        key = (read_key(timeout) or "").lower()
        if key in ("b", "esc"):
            request_clear()                     # the menu clears once on return
            return
        if scroll and key in ("up", "down", "pgup", "pgdn", "home", "end"):
            target = {"up": start - 1, "down": start + 1, "pgup": start - capacity,
                      "pgdn": start + capacity, "home": oldest, "end": tail}[key]
            top_line = None if target >= tail else max(oldest, target)
            force = True
        elif key == "r":
            force = True
        elif key == "c" and state[0] == "RUNNING" and state[2]:
            webbrowser.open(f"http://127.0.0.1:{state[2]}/#chat")
        elif key == "m" and state[0] == "RUNNING" and state[2]:
            webbrowser.open(f"http://127.0.0.1:{state[2]}/#monitor")


# ---------------------------------------------------------------------------
# UI - main menu.  Redrawn after a key, or when the running model's live line changes.

def status_color(status: str) -> str:
    return {
        "READY": GREEN,
        "PREPARE": YELLOW,
        "UNSUPPORTED": RED,
        "BROKEN": RED,
    }.get(status, "")


_LAST_MENU: str | None = None


def drafter_text(prof: dict | None) -> str:
    """The drafter a profile starts with, in the words the settings menu shows (pack_name for a drafter pack)."""
    if not prof:
        return "unknown (no profile)"
    mode = prof.get("drafting", "auto")
    if mode != "dflash2":
        return mode + " (Strata's own drafter options apply at every start)"
    return "dflash2 \u00b7 " + _set.pack_name(prof, _set.get_flag(prof, "--draft-model"))


def _label(label: str, text: str, width: int = 18) -> str:
    """One line of the head of the menu: a label in one column, its answer after it."""
    return "{0}{1}".format(label.ljust(width) + " ", text)


def drafter_lines(items: list[Item], pos: int, live) -> list[str]:
    """The drafter lines of the menu, each on its own line and each saying what it is about:

    "Drafter (running)" is the ENGINE's own answer - what the engine that is up now was started with, read from its
      start line in the engine log (live_status reads that line for the live status line, and the same answer is used
      here), so a profile that was never started is never mistaken for it.  Nothing is shown when no engine is up.
    "Drafter (profile)" is the setting of the profile the cursor is on, and only then; when the cursor is not on a
      [profile] row there is no such line, because a config or a GGUF row has no drafter setting of its own.
    """
    out = []
    if live:
        answer = live[4] if len(live) > 4 else None
        out.append(_label("Drafter (running):", answer["shown"] if answer else
                          "unknown: this TUI could not read the engine log of the running engine"))
    cur = items[pos] if 0 <= pos < len(items) else None
    if cur is not None and cur.kind == "profile":
        out.append(_label("Drafter (profile):", drafter_text(cur.profile)))
    return out


def model_header(items: list[Item], pos: int, model_root: Path, live=None) -> list[str]:
    lines = drafter_lines(items, pos, live)
    selected = items[pos] if 0 <= pos < len(items) else None
    if selected is not None and selected.kind == "profile" and selected.profile:
        lines.extend(env_menu_lines(official_info(selected.profile)))
        lines.extend(close_retry_lines(selected.profile))
    lines.append(_label("Model folder:", str(model_root)))
    return [DIM + line + RESET for line in lines]


def render_menu(items: list[Item], pos: int, model_root: Path, unsupported_count: int,
                show_unsupported: bool, notice: str) -> bool:
    """Builds the menu and paints it when it differs from what is on screen (the live line refreshes it). True when painted."""
    global _LAST_MENU
    live = LIVE.get() if LIVE is not None else None
    if LIVE is None:
        running = running_status([x for x in items if x.kind == "config"])
        live = (running[0], running[1], "", [], None) if running else None
    lines: list[str] = []

    lines.append(BOLD + "STRATA" + RESET)
    if live:
        port, h, line, diffs = live[0], live[1], live[2], live[3]
        lines.append(GREEN + "● Running" + RESET + f"  {h.get('model', 'unknown')}  :{port}")
        if line:
            lines.append("  " + (YELLOW if diffs else CYAN) + line + RESET)
        for d in diffs[:4]:
            lines.append(YELLOW + "  ! " + d + RESET)
    else:
        lines.append(DIM + "○ Stopped" + RESET)

    if notice:
        lines.append(CYAN + "  " + notice + RESET)

    lines.append("")
    lines.extend(model_header(items, pos, model_root, live))
    lines.append("")

    if not items:
        lines.append("  No downloaded models or saved profiles found.")
    else:
        for i, item in enumerate(items):
            mark = ">" if i == pos else " "
            col = status_color(item.status)
            source = {'profile': 'PROFILE', 'config': 'MODEL', 'gguf': 'MODEL', 'pack': 'MODEL',
                      'auxiliary': 'AUX'}.get(item.kind, item.kind.upper())
            refusal = ""
            if item.kind == "profile" and item.profile:
                r = item.profile["refusal"]
                refusal = (f"  {YELLOW}refusal-vector ON x{float(r['scale']):g}{RESET}" if r["enabled"]
                           else f"  {DIM}refusal-vector off{RESET}")
            lines.append(
                f"{BOLD if i == pos else ''}{mark} "
                f"{item.title[:64]:64} "
                f"{col}{item.status:11}{RESET} "
                f"{DIM}{source}{RESET}{refusal}"
            )

    lines.append("")
    if items:
        cur = items[pos]
        if cur.reason:
            lines.append(DIM + "  " + cur.reason[:135] + RESET)
        else:
            lines.append(DIM + f"  {cur.path}" + RESET)

    if unsupported_count:
        state = "shown" if show_unsupported else "hidden"
        lines.append(DIM + f"  {unsupported_count} non-launchable item(s) {state} · press U to toggle" + RESET)

    lines.append("")
    lines.append("↑/↓ Select   Enter Open/Prepare   L Launch profile   N Rename   Del Delete profile   R Refresh")
    lines.append("X Stop   C Chat   M Monitor   F Folder   U Unsupported   Q Quit")
    frame = "\n".join(lines) + "\n"
    if frame == _LAST_MENU and not CLEAR_NEXT:
        return False
    paint(frame)
    _LAST_MENU = frame
    return True


def choose_model_root(current: Path) -> Path:
    full_clear()
    print(BOLD + "MODEL FOLDER" + RESET)
    print()
    raw = input(f"Path [{current}]: ").strip().strip('"')
    request_clear()
    if not raw:
        return current
    p = Path(raw)
    if not p.exists():
        print()
        print(RED + "That folder does not exist." + RESET)
        print(DIM + "Press any key to return…" + RESET)
        read_key()
        request_clear()
        return current
    settings = load_settings()
    settings["model_root"] = str(p)
    save_settings(settings)
    return p


def open_strata(fragment: str, items: list[Item]):
    run = running_status([x for x in items if x.kind == "config"])
    port = run[0] if run else 8080
    webbrowser.open(f"http://127.0.0.1:{port}/{fragment}")


# ---------------------------------------------------------------------------
# load options - READY + Enter opens this small pre-load page instead of
# starting directly.  Only choosing Load actually starts the model.

VISION_FLAGS = {"Off": "no", "Auto": "yes", "GPU": "gpu", "CPU": "cpu"}
CONTEXT_CHOICES = [(32768, "32K"), (65536, "64K"), (131072, "128K"), (262144, "262K")]


def ctx_label(ctx) -> str:
    if isinstance(ctx, int) and ctx > 0:
        return f"{ctx // 1024}K"
    return "?"
























class LoadRunner:
    """Run ordered pre-start commands, then start and health-check the server."""

    def __init__(self, item: Item, pre_commands=()):
        self.item = item
        self.port = cfg_port(item.cfg or {})
        self.pre_commands = list(pre_commands or ())
        self.command_index = 0
        self.phase = "setup" if self.pre_commands else "serve"
        self.setup_proc = None
        self.serve = None                 # (Popen, port) - or False after the attempt
        self.started = False

    def model_name(self):
        return (self.item.cfg or {}).get("model_name") or self.item.path.stem

    def alive(self) -> bool:
        if self.phase == "setup":
            if self.setup_proc is None:
                command = self.pre_commands[self.command_index]
                self.setup_proc = _spawn_setup(
                    command, f"LOAD-SETTINGS {self.command_index + 1}/{len(self.pre_commands)} "
                    f"{self.item.title}")
                if self.setup_proc is None:
                    self.phase = "fail"
                    return False
            return self.setup_proc.poll() is None
        if self.phase == "serve":
            if not self.started:
                self.serve = start_item(self.item) or False
                self.started = True
            if self.serve is False:
                return False
            proc, port = self.serve
            return proc.poll() is None and health(port) is None
        return False                        # "fail" phase

    def finish(self):
        if self.phase == "setup":
            rc = self.setup_proc.returncode if self.setup_proc is not None else -1
            if rc != 0:
                return ("ERROR", f"settings update failed (exit {rc}) - see the log", None)
            self.command_index += 1
            self.setup_proc = None
            if self.command_index >= len(self.pre_commands):
                self.phase = "serve"
            return None
        if self.phase == "fail":
            return ("ERROR", "settings update did not start - see the log", None)
        live = health(self.port)
        if live and live.get('model') not in (None, self.model_name()):
            return ('ERROR', f":{self.port} is serving {live.get('model')}; {self.model_name()} not started", self.port)
        if self.serve is False:
            if live:
                return ("RUNNING", self.model_name(), self.port)
            return ("ERROR", "start did not begin - see the log", self.port)
        proc, port = self.serve
        if health(port):
            return ("RUNNING", self.model_name(), port)
        return ("ERROR", f"start exited ({proc.poll()}) while loading - see the log", port)


def cell_clip(text: str, width: int) -> str:
    """Bound a backend screen by terminal cells without splitting ANSI codes."""
    import unicodedata
    tokens = re.findall(r'\x1b\[[0-9;?]*[A-Za-z]|.', text)
    sizes = [0 if t.startswith('\x1b') or unicodedata.combining(t) else
             2 if unicodedata.east_asian_width(t) in ('W', 'F') else 1 for t in tokens]
    if sum(sizes) <= width:
        return text
    out, used = [], 0
    for token, size in zip(tokens, sizes):
        if used + size > max(0, width - 1):
            break
        out.append(token)
        used += size
    return ''.join(out) + '…' + (RESET if '\x1b' in text else '')


def text_input(prompt, max_len=64):
    """Small raw-key editor so Esc cancels without waiting for Enter on Windows."""
    if not sys.stdin.isatty():
        try:
            value = input(prompt)
            return None if '\x1b' in value else value
        except (EOFError, KeyboardInterrupt):
            return None
    value = ''
    while True:
        width = max(1, shutil.get_terminal_size((120, 40)).columns - 2)
        sys.stdout.write('\r' + cell_clip(prompt + value, width) + '\x1b[K')
        sys.stdout.flush()
        key = read_key() or ''
        if key.lower() == 'esc' or key == '\x03':
            return None
        if key.lower() == 'enter':
            return value
        if key in ('\b', '\x7f'):
            value = value[:-1]
        elif len(key) == 1 and key.isprintable() and len(value) < max_len:
            value += key


def confirm_text(title, text):
    """A small yes/no frame; Enter confirms the first choice, Esc/B keeps editing."""
    width = max(1, shutil.get_terminal_size((120, 40)).columns - 2)
    import textwrap
    pos = 0
    request_clear()
    while True:
        lines = [BOLD + title + RESET, '']
        lines += textwrap.wrap(text, width)
        lines += ['', ('> ' if pos == 0 else '  ') + 'Yes',
                  ('> ' if pos == 1 else '  ') + 'No',
                  '', '↑/↓ Select   Enter Confirm   Esc Cancel']
        paint('\n'.join(cell_clip(line, width) for line in lines) + '\n')
        key = (read_key() or '').lower()
        if key in ('up', 'down'):
            pos = 1 - pos
        elif key in ('enter', 'y'):
            return pos == 0
        elif key in ('esc', 'b', 'n'):
            return False











# ---------------------------------------------------------------------------
# your own launch profiles (profiles.py): kept outside the Strata folder, so an update or a setup run never rewrites them.
# The TUI writes a run config from the profile into its own state folder and starts Strata's serve/server.py with it.

import profiles as _prof            # noqa: E402
import live_status as _live         # noqa: E402
import update_check as _upd         # noqa: E402
import official_env as _oenv        # noqa: E402  this checkout: what Strata's own environment would be, and yours over it

PROFILES_DIR = _mcfg.profiles_dir()
STATE_DIR = _mcfg.state_dir()
COMPONENTS_DIR = _mcfg.components_dir()
DEFAULT_PROFILES_DIR = TUI_DIR / "profiles-default"
REFUSAL_WARNING = ("The vector's package describes it as a refusal-direction projection: with it on, the model declines far "
                   "fewer requests (a safety behaviour is removed) and its answers shift slightly. You are responsible for "
                   "what it writes. Strata measured 0.2-0.4% more time per token.")


def official_info(prof: dict) -> dict:
    """What environment a start of this model runs with, and who says every one of it: Strata's own answer for the model
    (its run config's "env", plus the rules setup.py writes for that model, recomputed here from the installed files -
    see official_env.py), with this profile's own "env" over it.  Read on every call, and writes nothing; the heavy
    parts of the answer are kept while the files behind them are unchanged, which is what lets the menu ask it often."""
    path, _cfg = _oenv.config_for(prof, ROOT)
    family, model, _, _ = config_identity(path) if path else (None, None, None, None)
    return _oenv.official_environment(prof, strata_root=ROOT, family=family, model=model,
                                      hip=_oenv.engine_is_hip(ROOT))


def run_config_for(prof: dict, engine_log: Path) -> dict:
    """The run config a profile starts from, with the environment of a start inside it: Strata's own values for the
    model, this profile's own values over them (profiles.run_config's official_env).  The profile file itself is never
    touched by this: only the run config the TUI writes for the engine gets the official layer."""
    return _prof.run_config(prof, strata_root=ROOT, components=COMPONENTS_DIR, log_path=engine_log,
                            official_env=official_info(prof)["official"])


def close_retry_lines(prof: dict) -> list[str]:
    return [_label("Close retry:", _prof.close_retry_label(prof))]


def env_menu_lines(info: dict) -> list[str]:
    """The main menu's two lines of the settings the switches in E are for: what a start runs with and who says so
    (official_env's own words for the value in force)."""
    tail, hc = info["tail_skip"], info["hc_q8"]
    return [_label("Tail skip:", tail["shown"]), _label("HC Q8:", hc["shown"])]


def seed_profiles():
    """The verified profile is always there (copied from the read-only verified file when missing) and read-only; an empty
    folder also gets the other shipped profiles. An existing file is never replaced."""
    try:
        PROFILES_DIR.mkdir(parents=True, exist_ok=True)
        empty = not any(PROFILES_DIR.glob("*.json"))
        for pid in _prof.PROTECTED_IDS:
            dst = PROFILES_DIR / f"{pid}.json"
            if not dst.exists():
                shutil.copyfile(_set.verified_file(), dst)
            _prof.set_readonly(dst)
        if empty:
            for src in sorted(DEFAULT_PROFILES_DIR.glob("*.json")):
                dst = PROFILES_DIR / src.name
                if not dst.exists():
                    shutil.copyfile(src, dst)
    except OSError:
        pass


def profile_run_paths(pid: str) -> tuple[Path, Path]:
    """(the run config the TUI writes, the engine log) of one profile, both in the state folder."""
    return STATE_DIR / "run" / f"{pid}.json", STATE_DIR / "logs" / f"{pid}.engine.log"


def profile_item(path: Path, prof: dict | None, problem: str = "") -> Item:
    pid = _prof.profile_id(path)
    run_path, engine_log = profile_run_paths(pid)
    if prof is None:
        return Item(kind="profile", title=f"[profile] {pid}", status="BROKEN", path=run_path,
                    reason=f"{path.name}: {problem}", profile_path=path)
    try:
        cfg = run_config_for(prof, engine_log)
        missing = _prof.missing_files(prof, ROOT)
    except (_prof.ProfileError, OSError) as e:
        cfg, missing = None, [str(e)]
    reason = ("missing " + "; ".join(missing)) if missing else \
        f"{path}  ·  {prof['drafting']}  ·  refusal vector {_prof.refusal_label(prof)}" + \
        ("  ·  read-only (verified): A saves a copy from settings" if _prof.is_protected(path) else "  ·  Del moves it to _deleted")
    return Item(kind="profile", title=f"[profile] {prof['name']}", status="BROKEN" if missing or cfg is None else "READY",
                path=run_path, cfg=cfg, reason=reason, profile_path=path, profile=prof)


def _protected_model_missing(path: Path, prof: dict | None) -> bool:
    """A protected (verified) profile whose model files are gone: it cannot be deleted, so the menu hides it
    instead. The file itself is left untouched and the row comes back once the model files are restored."""
    if prof is None or not _prof.is_protected(path):
        return False
    try:
        return bool(_prof.missing_files(prof, ROOT))
    except (_prof.ProfileError, OSError):
        return False


def profile_items() -> list[Item]:
    seed_profiles()
    return [profile_item(p, prof, problem) for p, prof, problem in _prof.list_profiles(PROFILES_DIR)
            if not _protected_model_missing(p, prof)]


def write_run_config(item: Item) -> None:
    item.path.parent.mkdir(parents=True, exist_ok=True)
    Path(item.cfg["log"]).parent.mkdir(parents=True, exist_ok=True)
    tmp = item.path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(item.cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(item.path)


def update_report_page(report: dict) -> bool:
    """The engine changed since the last start: how Strata's own files differ from the profile. Enter starts with the
    profile unchanged, Esc cancels. Nothing is changed anywhere."""
    width = max(60, shutil.get_terminal_size((120, 40)).columns - 2)
    lines = [BOLD + YELLOW + f"Engine changed: {report['previous']} -> {report['version']}" + RESET, "",
             "Your profile is used as it is. Strata's own launch files now differ from it as follows",
             DIM + "(for review only: nothing was changed; Strata puts its drafter flags on at start, per its \"drafting\")" + RESET, ""]
    if not report["sources"]:
        lines.append("  No Strata file for this model was found.")
    for label, diffs in report["sources"]:
        lines.append(BOLD + "  " + label + RESET)
        lines += [("    " + d) for d in diffs] or [DIM + "    same as the profile" + RESET]
        lines.append("")
    lines += ["", "Enter Start with the profile   Esc Cancel"]
    request_clear()
    paint("\n".join(cell_clip(x, width) for x in lines) + "\n")
    while True:
        key = (read_key() or "").lower()
        if key == "enter":
            return True
        if key in ("esc", "b", "q"):
            return False


def start_profile(item: Item) -> None:
    if item.status != "READY":
        log_page("ERROR", item.reason, sources=[])
        return
    prof = item.profile
    report = _upd.check(prof, strata_root=ROOT, components=COMPONENTS_DIR, state=STATE_DIR, record=False)
    if report["changed"] and not update_report_page(report):
        return
    if report["version"]:
        _upd.mark_seen(STATE_DIR, report["version"])
    port = prof["port"]
    live = health(port)
    if live:
        actual = live.get("model") or "unknown"
        log_page("ERROR" if actual != prof["model_name"] else "RUNNING",
                 f":{port} is already serving {actual}; stop it first to start this profile", port)
        return
    try:
        item.cfg = run_config_for(prof, Path(item.cfg["log"]))
        write_run_config(item)
    except (OSError, _prof.ProfileError) as e:
        log_page("ERROR", f"run config not written: {e}", port)
        return
    append_log(f"Profile {item.profile_path} -> {item.path} (engine options: {' '.join(_prof.engine_argv(prof, ROOT))})")
    runner = LoadRunner(item)
    log_page("LOADING", prof["model_name"], port,
             extra=f"profile {_prof.profile_id(item.profile_path)} · refusal vector {_prof.refusal_label(prof)}",
             sources=[LOG_FILE, Path(item.cfg["log"])], active=runner.alive, finished=runner.finish,
             banner=f"==== MODEL READY · http://127.0.0.1:{port} ====", scroll=True,
             header=model_header([item], 0, default_model_root()))


def _wrap_argv(argv: list[str], width: int) -> list[str]:
    out, cur = [], ""
    for g in _prof.groups(argv):
        part = " ".join(g)
        if cur and len(cur) + 1 + len(part) > width:
            out.append(cur)
            cur = part
        else:
            cur = f"{cur} {part}".strip()
    return out + ([cur] if cur else [])


# ---------------------------------------------------------------------------
# settings menu (settings_spec.py): every option of a profile, its verified default, what it does and costs

import settings_spec as _set        # noqa: E402


def profile_running(path: Path) -> int | None:
    """The port when the model on it was started by this TUI from this profile file, else None."""
    rt = runtime_load() or {}
    try:
        same = rt.get("profile") and Path(rt["profile"]).resolve() == Path(path).resolve()
    except OSError:
        same = False
    port = int(rt.get("port") or 0)
    return port if same and port and health(port) else None


def launch_command_lines(prof: dict, run_path: Path, width: int) -> list[str]:
    """What a start runs: the server (with its environment) and the engine command the server builds from the profile."""
    folder = _prof.active_engine_folder(COMPONENTS_DIR)
    exe = (folder / ("strata.exe" if os.name == "nt" else "strata")) if folder else Path("<engine not found>")
    info = official_info(prof)
    env = {"STRATA_NO_PRESET": "1", **info["final"]}
    lines = [BOLD + "Environment" + RESET] + [
        f"  {k}={v}" + (f"{DIM}   (official: the run config Strata made for this model, plus setup's rules for it)"
                        if info["source"].get(k) == "official" and k != "STRATA_NO_PRESET" else
                        f"{DIM}   (your profile){RESET}" if info["source"].get(k) == "profile" else "")
        for k, v in env.items()]
    if info["retired"]:
        lines.append(DIM + "  retired settings in your profile, the engine does not read them: " +
                     ", ".join(sorted(info["retired"])) + " (E shows them)" + RESET)
    if not info["config"]:
        lines.append(DIM + "  no Strata run config of this model was found: the official layer has nothing to add" + RESET)
    lines += [BOLD + "Server" + RESET,
              f"  {normal_python()} {ROOT / 'serve' / 'server.py'} --engine strata --config {run_path} --port {prof['port']}"]
    lines += close_retry_lines(prof)
    server = prof.get("server") or {}
    if server:
        lines.append("  run config: " + json.dumps(server))
    lines += [BOLD + "Engine (started by the server)" + RESET, f"  {exe} --serve"]
    lines += ["    " + x for x in _wrap_argv(_prof.engine_argv(prof, ROOT), width - 6)]
    if (prof.get("vision") or {}).get("mode", "off") != "off":
        v = prof["vision"]
        lines.append(f"  picture reader: {v['mode']}, up to {v.get('max_tokens', 300)} tokens a picture, mmproj {v['mmproj']}")
    if prof.get("drafting") == "dflash2":
        lines.append(DIM + "  (Strata picks the DFlash2 pack and writes --draft-fallback none itself; the live line checks the real "
                           "command after the start)" + RESET)
    return lines


def confirm_page(title: str, body: list[str], yes: str = "Enter Confirm", no: str = "Esc Cancel") -> bool:
    width = max(60, shutil.get_terminal_size((120, 40)).columns - 2)
    request_clear()
    paint("\n".join(cell_clip(x, width) for x in [BOLD + title + RESET, ""] + body + ["", f"{yes}   {no}"]) + "\n")
    while True:
        key = (read_key() or "").lower()
        if key in ("enter", "y"):
            return True
        if key in ("esc", "b", "n", "q"):
            return False


def delete_profile(item: Item | None) -> str:
    """Del on a profile row: after a confirmation, the file moves to <profiles>/_deleted/ (found again there). Returns the notice."""
    if item is None or item.kind != "profile" or item.profile_path is None:
        return "Del deletes a profile: select a [profile] row first"
    path = item.profile_path
    if _prof.is_protected(path):
        return f"{path.name} holds the verified settings and cannot be deleted"
    rt = runtime_load() or {}
    try:
        mine = bool(rt.get("profile")) and Path(rt["profile"]).resolve() == path.resolve()
    except OSError:
        mine = False
    if mine and health(int(rt.get("port") or 0)):
        return f"{path.name} is running on :{rt.get('port')}: stop it first (X), then delete it"
    if not confirm_page("Delete this profile?",
                        [f"File: {path}", f"It moves to: {path.parent / _prof.TRASH}\\ (with a time stamp; move it back to restore it)",
                         f"Name: {(item.profile or {}).get('name', path.stem)}"],
                        yes="Enter Delete", no="Esc Keep"):
        return "nothing deleted"
    try:
        dest = _prof.soft_delete(path)
    except (_prof.ProfileError, OSError) as e:
        return f"not deleted: {e}"
    append_log(f"Profile {path} moved to {dest}")
    return f"moved to {dest}"


def rename_profile(item: Item | None) -> str:
    """N on a profile row: asks for a new shown name and saves it in the profile ("name"). The file name, and so the
    run config, the log and a running model, are not touched. Returns the notice."""
    if item is None or item.kind != "profile" or item.profile_path is None:
        return "N renames a profile: select a [profile] row first"
    path = item.profile_path
    if _prof.is_protected(path):
        return f"{path.name} holds the verified settings and cannot be renamed"
    if item.profile is None:
        return f"{path.name} cannot be read, so it cannot be renamed: {item.reason}"
    old = item.profile.get("name", path.stem)
    sys.stdout.write("\n")
    typed = text_input(f"New name for \"{old}\" (Enter empty or Esc cancels): ", max_len=120)
    request_clear()
    new = (typed or "").strip()
    if not new or new == old:
        return "name not changed"
    try:
        _prof.rename(path, new)
    except (_prof.ProfileError, OSError, ValueError) as e:
        return f"not renamed: {e}"
    append_log(f"Profile {path} renamed: {old!r} -> {new!r}")
    return f"renamed \"{old}\" to \"{new}\" ({path.name}; the old file is kept as .json.bak)"


# ---------------------------------------------------------------------------
# a Strata config (a CONFIG row) -> a profile: the same settings menu for every Qwen3.8-Flash-Next model

FLASH_NEXT_FAMILIES = ("qwen", "unsloth", "gyro")


def profile_from_config(item: Item) -> dict:
    """A new profile for the model of a Strata run config: the model's files (pack, GGUF, tokenizer, picture reader) from
    the config, every other option from the verified settings. The config's own engine environment is kept (for example
    STRATA_HC_Q8 for Unsloth files) except STRATA_ROUTE_TAIL_SKIP, which the settings menu shows as its own option."""
    cfg = item.cfg or {}
    args = [str(a) for a in cfg.get("args") or []]
    flag = lambda f: _prof.flag_value(args, f)
    if not flag("--pack") or not flag("--native") or not cfg.get("tokenizer"):
        raise _prof.ProfileError("this Strata config names no --pack, --native or tokenizer")
    prof = json.loads(json.dumps(_set.verified()))
    prof["name"] = re.sub(r"\s+·\s+\d+K$", "", item.title).strip()      # the row's "· 52K" is Strata's context, not the profile's
    prof["model_name"] = cfg.get("model_name") or item.path.stem
    prof["model"] = {k: v for k, v in (("pack", flag("--pack")), ("native", flag("--native")), ("ple_gguf", flag("--ple-gguf")),
                                        ("expert_profile", flag("--expert-profile")), ("tokenizer", cfg.get("tokenizer"))) if v}
    vision = cfg.get("vision") if isinstance(cfg.get("vision"), dict) else None
    if vision and vision.get("mmproj"):
        prof["vision"] = {"mode": "gpu" if vision.get("gpu") else "cpu", "mmproj": vision["mmproj"],
                          "threads": int(vision.get("threads", 6)), "max_tokens": int(vision.get("max_tokens", 300))}
    else:
        prof["vision"] = {"mode": "off"}
        prof["args"] = _prof.without(prof["args"], ["--vision"])
    env = dict(prof.get("env") or {})
    env.update({str(k): str(v) for k, v in (cfg.get("env") or {}).items() if k != "STRATA_ROUTE_TAIL_SKIP"})
    prof["env"] = env
    prof.pop("drafter_options", None)
    pack = strata_draft_pack(prof)
    if pack and _prof.flag_value(prof["args"], "--draft-model") is not None:
        i = prof["args"].index("--draft-model")
        prof["args"][i + 1] = pack
    _prof.validate(prof)
    return prof


def strata_draft_pack(prof: dict) -> str | None:
    """The DFlash2 pack Strata itself will start this profile with on this PC (strata_control/drafting.py: the tuned pack
    where the model and card class have one and it is here, else the stock one), so the profile names what really runs.
    None when it cannot be told (another Strata version, no card answer)."""
    try:
        from strata_control import drafting as D
        backend, archs = D.detect_hardware()
        argv = _prof.engine_argv(prof, ROOT)
        data_dir = D.data_dir_of(argv)
        folder = _prof.active_engine_folder(COMPONENTS_DIR)
        exe = str(folder / ("strata.exe" if os.name == "nt" else "strata")) if folder else None
        cfg = {"args": argv, "model_name": prof["model_name"], "gpu": 0}
        vram = D.card_vram_mib(cfg, backend, archs)
        tuned = D.tuned_applies(backend, prof["model_name"], archs, args=argv, vram_mib=vram)
        pack = D.pack_path(data_dir, exe, model_name=prof["model_name"], backend=backend, tuned=tuned)
        return str(pack) if Path(pack).is_file() else None
    except Exception:  # noqa: BLE001 - keep the verified pack; the live line still shows what really ran
        return None


def new_profile_id(model_name: str) -> str:
    """A free file name for a new profile of this model: the model name without the family prefix, then -2, -3..."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", model_name.removeprefix("qwen3.8-flash-next-")).strip("-.") or "model"
    stem = stem[:56]
    pid, n = stem, 2
    while (PROFILES_DIR / f"{pid}.json").exists() or _prof.is_protected(Path(f"{pid}.json")):
        pid, n = f"{stem}-{n}", n + 1
    return pid


def config_profile_page(item: Item, *, launch: bool = False) -> None:
    """Launch or edit a prepared model using its working profile."""
    # A disposable working profile opens the full settings without adding a
    # saved shortcut. "Save as" explicitly promotes it to a real profile.
    draft_dir = STATE_DIR / 'model-drafts'
    try:
        draft = draft_dir / ('model-' + _smash(str(item.path.resolve()))[:16] + '.json')
        if not draft.exists():
            draft_dir.mkdir(parents=True, exist_ok=True)
            _prof.save(draft, profile_from_config(item))
        if launch:
            start_profile(profile_item(draft, _prof.load(draft)))
        else:
            settings_page(draft)
    except (_prof.ProfileError, OSError, ValueError) as exc:
        log_page('ERROR', str(exc), None, sources=[])
    return

def restart_profile(path: Path) -> None:
    """Stops the model this TUI started, then starts the profile again."""
    rt = runtime_load() or {}
    port = int(rt.get("port") or 0)
    request_clear()
    paint(BOLD + f"Stopping {rt.get('model_name') or 'Strata'} on :{port} ..." + RESET + "\n")
    stop_owned()
    for _ in range(40):
        if not health(port):
            break
        time.sleep(0.25)
    if health(port):
        log_page("ERROR", f"still running on :{port}; not restarted - see the log", port)
        return
    try:
        prof = _prof.load(path)
    except (OSError, ValueError) as e:
        log_page("ERROR", f"{path.name}: {e}", None, sources=[])
        return
    item = profile_item(path, prof)
    if item.status != "READY":
        log_page("ERROR", item.reason, None, sources=[])
        return
    start_profile(item)


def _settings_input(it, cur: str) -> str | None:
    """Asks for a value: a letter picks a preset, free text is a value (when the item takes one)."""
    letters = "abcdefgh"
    presets = "   ".join(f"[{letters[i]}] {c}" for i, c in enumerate(it.choices))
    allowed = ("type a value: " + it.hint) if it.free else ""
    sys.stdout.write("\n")
    v = text_input(f"{it.label} (now {cur})  {presets}  {allowed}  Esc cancels: ", max_len=400)
    if v is None:
        return None
    v = v.strip()
    if len(v) == 1 and v.lower() in letters[:len(it.choices)]:
        return it.choices[letters.index(v.lower())]
    if not it.free and v not in it.choices:
        raise _set.Invalid(f"{it.label}: choose one of {', '.join(it.choices)}")
    return v


def settings_page(path: Path):
    """Edit a model or profile. L launches the draft, while S saves it for future starts."""
    try:
        saved = _prof.load(path)
    except (OSError, ValueError) as e:
        log_page("ERROR", f"{Path(path).name}: {e}", None, sources=[])
        return None
    verified = _set.verified()
    prof = json.loads(json.dumps(saved))
    pos, notice, error = 0, "", ""
    while True:
        width = max(70, min(170, shutil.get_terminal_size((120, 40)).columns - 2))
        items = _set.env_items(official_info(prof)) + _set.with_dynamic(_set.visible(prof), prof)
        pos = max(0, min(pos, len(items) - 1))
        dirty = not _set.same(prof, saved)
        head = [BOLD + "SETTINGS  " + prof["name"] + RESET + (YELLOW + "   * unsaved changes" + RESET if dirty else ""),
                DIM + f"{path}   ·   verified defaults (read-only): {_set.verified_file()}" + RESET, ""]
        # every row of the list (group headings too); `sel` is the row of the selected option
        rows, sel, group = [], 0, None
        short = lambda s, n: s if len(s) <= n else "…" + s[-(n - 1):]      # paths: keep the file name end
        for i, it in enumerate(items):
            if it.group != group:
                group = it.group
                rows.append(CYAN + group + RESET)
            cur, dflt = it.get(prof), it.get(verified)
            diff = cur != dflt
            mark = ">" if i == pos else " "
            val = (YELLOW + BOLD if diff else "") + f"{short(cur, 28):28}" + RESET
            tag = (DIM + "locked " + RESET) if it.locked else (YELLOW + "changed" + RESET if diff else "       ")
            if i == pos:
                sel = len(rows)
            rows.append(f"{BOLD if i == pos else ''}{mark} {_set.title(it)[:22]:22} {DIM}{it.label[:26]:26}{RESET} {tag} {val} "
                        f"{DIM}default {short(dflt, 22)}{RESET}")
        it = items[pos]
        foot = ["", BOLD + _set.title(it) + RESET + f" ({it.label})  " + it.desc]
        if it.locked:
            foot.append(DIM + "  locked: " + it.locked + RESET)
        else:
            opts = ", ".join(it.choices)
            foot.append(DIM + "  values: " + (opts + (" or " if it.free and opts else "") if opts else "") +
                        (it.hint if it.free else "") + RESET)
        if error:
            foot.append(RED + "  " + error + RESET)
        if notice:
            foot.append(CYAN + "  " + notice + RESET)
        foot += ["", "↑/↓ Select   Enter Change   D Restore this option   R Restore all",
                 "S Save   L Launch with current settings   A Save as profile   Esc Back"]
        # the list scrolls inside what the terminal can show, so the top rows are never pushed off screen
        height = shutil.get_terminal_size((120, 40)).lines
        room = max(5, height - len(head) - len(foot) - 3)       # 2 for the "more" markers, 1 so the last line does not scroll
        if len(rows) <= room:
            shown, above, below = rows, 0, 0
        else:
            top = min(max(0, sel - room // 2), len(rows) - room)
            if top > 0 and rows[top - 1].startswith(CYAN) and sel < top - 1 + room:   # keep a group heading with its first option
                top -= 1
            shown, above, below = rows[top:top + room], top, len(rows) - (top + room)
        body = ([DIM + f"  ↑ {above} more" + RESET] if above else [""]) + shown + \
               ([DIM + f"  ↓ {below} more" + RESET] if below else [""])
        lines = head + body + foot
        request_clear()
        paint("\n".join(cell_clip(x, width) for x in lines) + "\n")
        key = (read_key() or "").lower()
        notice, error = "", ""
        if key == "up":
            pos = (pos - 1) % len(items)
        elif key == "down":
            pos = (pos + 1) % len(items)
        elif key == "enter":
            if it.locked:
                error = "locked: " + it.locked
                continue
            try:
                text = _settings_input(it, it.get(prof))
                if text is None:
                    continue
                new = _set.apply(it, prof, text)
                if it.key == "refusal" and new["refusal"]["enabled"] and not prof["refusal"]["enabled"]:
                    if not confirm_text("Turn the refusal vector on?", REFUSAL_WARNING):
                        continue
                prof = new
                notice = f"{it.label} = {it.get(prof)} (not saved yet)"
            except _set.Invalid as e:
                error = f"refused: {e}"
        elif key == "d":
            if it.locked:
                error = "locked: " + it.locked
                continue
            try:
                prof = _set.restore(it, prof, verified)
                notice = f"{it.label} back to the verified {it.get(prof)} (not saved yet)"
            except _set.Invalid as e:
                error = f"refused: {e}"
        elif key == "r":
            if confirm_page("Restore every option to the verified defaults?",
                            ["Changed now: " + (", ".join(_set.changed_items(prof, verified)) or "nothing")]):
                prof = _set.restore_all(prof, verified)
                notice = "all options back to the verified defaults (not saved yet)"
        elif key in ("s", "a", "l"):
            try:
                _prof.validate(prof)
            except _prof.ProfileError as e:
                error = f"cannot {'launch' if key == 'l' else 'save'}: {e}"
                continue
            if key == "l":
                start_profile(profile_item(path, prof))
                continue
            target, new_name = path, None
            if key == "s" and _prof.is_protected(path):
                error = "the verified profile is read-only: A saves these settings as a new profile"
                continue
            if key == "a":
                sys.stdout.write("\n")
                fid = text_input("New profile file name (letters, digits, . _ -; e.g. long-chat; Esc cancels): ")
                if fid is None:
                    continue
                title = text_input("Shown name (e.g. Long chat; Enter = file name): ", max_len=120)
                new_name = (title or "").strip() or fid.strip()
                target = PROFILES_DIR / f"{fid.strip()}.json"
            out = json.loads(json.dumps(prof))
            if new_name:
                out["name"] = new_name
            run_path = profile_run_paths(_prof.profile_id(target))[0]
            body = [f"Profile file: {target}", "Changed from the verified defaults: " +
                    (", ".join(_set.changed_items(out, verified)) or "none"), ""] + launch_command_lines(out, run_path, width)
            if not confirm_page("Save these settings? A start will run:", body, yes="Enter Save"):
                continue
            try:
                if key == "a":
                    target = _prof.save_as(PROFILES_DIR, _prof.profile_id(target), out)
                else:
                    _prof.save(target, out)
            except (_prof.ProfileError, OSError) as e:
                error = f"not saved: {e}"
                continue
            path, saved, prof = target, out, json.loads(json.dumps(out))
            notice = f"saved to {target.name} (the old file is kept as .json.bak)"
            port = profile_running(target)
            if port is not None:
                if confirm_page("Restart the engine now?",
                                [f"{prof['model_name']} is running on :{port} from this profile with the old settings.",
                                 "The new settings apply only after a restart (the conversation cache is lost)."],
                                yes="Enter Restart now", no="Esc Later"):
                    restart_profile(target)
                    return profile_item(target, _prof.load(target))
                notice += "; the running engine keeps the old settings until it is restarted"
            elif health(prof["port"]):
                notice += f"; :{prof['port']} is serving a model this TUI did not start from this profile - stop it before starting this one"
        elif key in ("esc", "b", "q"):
            if dirty and not confirm_page("Leave without saving?", ["Changed (not saved): " +
                                          ", ".join(i.label for i in _set.ITEMS if i.get(prof) != i.get(saved))],
                                          yes="Enter Discard changes", no="Esc Keep editing"):
                continue
            try:
                return profile_item(path, _prof.load(path))
            except (OSError, ValueError):
                return None


def drafter_of_start(snap: dict, prof: dict | None) -> dict:
    """What the engine that is up drafts with, from its OWN start line in the engine log (live_status.parse_start reads
    that line of the server's log), with the pack named in the words of the settings menu.  Nothing of a profile is
    asked here; only the value the engine's command line names, and who said it.

    The dict's "shown" is the menu's line; the whole dict is kept for the tests and for a second opinion elsewhere."""
    start = snap.get("start") or {}
    argv, mode = start.get("argv"), start.get("drafter")
    if argv is None:
        return {"shown": "unknown: the engine log of this start holds no \"engine started:\" line",
                "pack": None, "mode": mode, "source": "engine log"}
    draft = _prof.flag_value(argv, "--draft-model")
    if mode == "off" or not draft:
        shown = "no drafter (its command line names no drafter file)"
    elif mode == "dflash2":
        shown = "dflash2 \u00b7 " + (_set.pack_name(prof, draft) if prof else Path(draft).name)
    else:
        shown = f"{mode or 'unknown'} (its command line names {Path(draft).name}, and the log says {mode or 'nothing'})"
    return {"shown": shown, "pack": draft, "mode": mode, "source": "engine log"}


class LiveStatus:
    """The main menu's live line: polled in the background every `interval` seconds, so a slow answer never holds a key.
    The tuple is (port, health, the live line, the arg differences, the drafter of the engine that is up)."""

    def __init__(self, interval: float = 2.0):
        self.interval = interval
        self.lock = threading.Lock()
        self.value: tuple | None = None          # (port, health, status line, arg differences) or None when nothing runs
        self._logs: dict[tuple, str | None] = {}   # (port, model) -> engine log of a server started elsewhere (looked up once)
        self._stop = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _probe(self):
        rt = runtime_load() or {}
        ports = dict.fromkeys((int(rt.get("port") or 8080), 8080))
        for port in ports:
            h = health(port)
            if not h:
                continue
            prof = None
            if rt.get("profile") and int(rt.get("port") or 0) == port:
                try:
                    prof = _prof.load(Path(rt["profile"]))
                except (OSError, ValueError):
                    prof = None
            engine_log = rt.get("engine_log") if int(rt.get("port") or 0) == port else None
            if not engine_log:                   # started elsewhere (Strata's Terminal or app): find its run config's log
                key = (port, h.get("model"))
                if key not in self._logs:
                    local = os.environ.get("LOCALAPPDATA")
                    folders = [STATE_DIR / "run", ROOT] + ([Path(local) / "Strata" / "launch"] if local else [])
                    self._logs[key] = _live.engine_log_of_server(port, folders)
                engine_log = self._logs[key]
            snap = _live.snapshot(port, engine_log, prof, ROOT if prof else None)
            return (port, h, _live.status_line(snap), snap.get("diffs") or [], drafter_of_start(snap, prof))
        return None

    def _run(self):
        while not self._stop.is_set():
            try:
                value = self._probe()
            except Exception:                    # noqa: BLE001 - the menu keeps working without a status line
                value = None
            with self.lock:
                self.value = value
            self._stop.wait(self.interval)

    def get(self):
        with self.lock:
            return self.value


LIVE: LiveStatus | None = None


def choose_model_action(item: Item) -> str | None:
    choices = ("Launch", "Settings")
    selected, shown = 0, None
    while True:
        if selected != shown:
            width = max(1, shutil.get_terminal_size((120, 40)).columns - 1)
            rows = [BOLD + item.title + RESET, ""]
            rows.extend(
                f"{CYAN}> {label}{RESET}" if index == selected else f"  {label}"
                for index, label in enumerate(choices)
            )
            rows.extend(["", "↑/↓ Select   Enter Confirm   Esc Back"])
            paint("\n".join(cell_clip(row, width) for row in rows) + "\n")
            shown = selected
        key = (read_key() or "").lower()
        if key in ("up", "down"):
            selected = 1 - selected
        elif key == "enter":
            return choices[selected].lower()
        elif key in ("esc", "b", "q"):
            return None


def main():
    global LIVE
    maintain_files()
    enable_ansi()
    LIVE = LiveStatus()
    model_root = default_model_root()
    show_unsupported = False
    items, unsupported_count = all_items(model_root, show_unsupported)
    pos = 0
    notice = ""

    while True:
        pos = max(0, min(pos, max(0, len(items) - 1)))
        render_menu(items, pos, model_root, unsupported_count, show_unsupported, notice)
        key = (read_key(1.0) or "").lower()       # the running model's live line refreshes once a second
        if not key:
            continue                              # nothing pressed: repaint only if the live line changed
        notice = ""
        if key not in ("up", "down"):
            request_clear()                       # another page may be on screen when we come back

        if key == "up" and items:
            pos = (pos - 1) % len(items)
        elif key == "down" and items:
            pos = (pos + 1) % len(items)
        elif key == "enter" and items:
            item = items[pos]
            request_clear()
            if ((item.kind == "profile" and item.profile is not None)
                    or (item.kind == "config" and item.status == "READY")):
                action = choose_model_action(item)
                request_clear()
                if action is None:
                    continue
                if item.kind == "config":
                    config_profile_page(item, launch=(action == "launch"))
                elif action == "launch":
                    start_profile(item)
                else:
                    settings_page(item.profile_path)
            elif item.status == "PREPARE":
                process = prepare(item)
                if process:
                    pname = f"{family_title(item.family)} {item.model}"
                    if item.variant:
                        pname += f" · {item.variant}"
                    extra = (ctx_label(item.context) if item.context else
                             'Backend default' if 'models' in official_families().get(item.family, {})
                             else ctx_label(DEFAULT_CONTEXT))
                    log_page(
                        "PREPARING", pname, None, extra=extra,
                        sources=[LOG_FILE],
                        active=lambda: process.poll() is None,
                        finished=lambda: (
                            ("PREPARED", pname, None)
                            if process.returncode == 0 else
                            ("ERROR", f"prepare failed (exit {process.returncode}) - see the log", None)
                        ),
                        hint="Preparing the model pack... this may take several minutes.",
                    )
                else:
                    log_page("ERROR", "prepare failed to start", None, sources=[LOG_FILE])
            else:
                log_page("ERROR", item.reason or f"{item.status}: no action available",
                         None, sources=[])
            items, unsupported_count = all_items(model_root, show_unsupported)
            pos = 0
        elif key == "r":
            items, unsupported_count = all_items(model_root, show_unsupported)
            pos = 0
        elif key in ("e", "l"):
            cur = items[pos] if items else None
            if cur is not None and cur.kind == "profile" and cur.profile is not None:
                if key == "l":
                    start_profile(cur)
                else:
                    settings_page(cur.profile_path)
                items, unsupported_count = all_items(model_root, show_unsupported)
            else:
                notice = "Select a saved profile first, or press Enter on a ready model"
        elif key == "del":
            cur = items[pos] if items else None
            notice = delete_profile(cur)
            items, unsupported_count = all_items(model_root, show_unsupported)
        elif key == "n":
            cur = items[pos] if items else None
            notice = rename_profile(cur)
            items, unsupported_count = all_items(model_root, show_unsupported)
        elif key == "x":
            request_clear()
            rt = runtime_load() or {}
            expected = rt.get("model_name") or "Strata"
            stop_port = int(rt.get("port", 8080) or 8080)
            stop_thread = stop_in_background()
            log_page(
                "STOPPING", expected, None,
                sources=[LOG_FILE],
                active=stop_thread.is_alive,
                finished=lambda: (
                    ("STOPPED", expected, None)
                    if not health(stop_port) else
                    ("ERROR", "still running - see the log", stop_port)
                ),
                record_finished=False,
            )
            items, unsupported_count = all_items(model_root, show_unsupported)
        elif key == "c":
            open_strata("#chat", items)
        elif key == "m":
            open_strata("#monitor", items)
        elif key == "f":
            model_root = choose_model_root(model_root)
            items, unsupported_count = all_items(model_root, show_unsupported)
            pos = 0
        elif key == "u":
            show_unsupported = not show_unsupported
            items, unsupported_count = all_items(model_root, show_unsupported)
            pos = 0
        elif key in ("q", "esc"):
            full_clear()
            return


if __name__ == "__main__":
    main()
