"""Strata Manager - the manager's own configuration.

Single source of truth for the three paths/ports the whole manager uses:
  STRATA_ROOT     the Strata install (setup.py, serve/); optional: found automatically (detect_strata_root)
  STRATA_API      the Strata server's own API origin (proxied under MANAGER_PORT)
  MANAGER_PORT    this manager's own local port

The values are read from manager.env next to this file (KEY=VALUE, '#' comments).
Environment variables with the same names override the file (used by tests and the
launchers).  Nothing is hard-coded in the program: manager.env is the only place the
paths/ports live.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / "manager.env"

KEYS = ("STRATA_ROOT", "STRATA_API", "MANAGER_PORT", "STRATA_COMPONENTS_DIR", "STRATA_TUI_PROFILES", "STRATA_TUI_STATE",
        "STRATA_TUI_VERIFIED")
DEFAULTS = {k: "" for k in KEYS}
DEFAULT_PORT = 8275
DEFAULT_API = "http://127.0.0.1:8080"
#: your own launch profiles and the TUI's generated run configs and logs: outside the Strata folder, so an update never touches them
DEFAULT_PROFILES = r"C:\AI\strata-tui\profiles" if os.name == "nt" else "~/.local/share/strata-tui/profiles"
DEFAULT_STATE = r"C:\AI\strata-tui\state" if os.name == "nt" else "~/.local/share/strata-tui/state"


def _parse_env(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load() -> dict:
    """The configuration: manager.env, overridden by environment variables."""
    cfg = dict(DEFAULTS)
    try:
        cfg.update(_parse_env(ENV_FILE.read_text(encoding="utf-8")))
    except OSError:
        pass
    for k in KEYS:
        if os.environ.get(k):
            cfg[k] = os.environ[k]
    cfg["MANAGER_PORT"] = cfg["MANAGER_PORT"] or str(DEFAULT_PORT)
    cfg["STRATA_API"] = cfg["STRATA_API"] or DEFAULT_API
    return cfg


def manager_root() -> Path:
    """This manager's folder (where manager.env, gui/, STRATA-TUI.py live)."""
    return HERE


def _own_source_dir(root: Path) -> Path:
    """0.2.16 separates Python sources from user configs in the install root."""
    root = Path(root)
    return root / 'terminal' if (root / 'terminal' / 'setup.py').is_file() else root


def active_control_dir(root: Path) -> Path | None:
    """The ACTIVE control component of an installer-made Strata (components/control/active.json names its folder), when
    that folder holds setup.py and serve/server.py; None otherwise.  Strata's own Terminal hands every command to it
    (terminal/current/strata.py -> components/control/<active>/strata.py), so it is the setup.py and serve/server.py
    Strata itself runs; terminal/current is only the launcher and stays at the version it was installed with."""
    root = Path(root)
    if not _is_official_install(root):
        return None
    for components in (_components_for(root), root.parent.parent / "components"):    # <data>/terminal/<ver> -> <data>/components
        try:
            active = json.loads((components / "control" / "active.json").read_text(encoding="utf-8"))
            folder = components / "control" / str(active.get("folder") or active.get("version") or "")
            if active.get("folder") or active.get("version"):
                if (folder / "setup.py").is_file() and (folder / "serve" / "server.py").is_file():
                    return folder
        except (OSError, ValueError, AttributeError):
            continue
    return None


def source_dir(root: Path) -> Path:
    """Where the Python sources Strata runs live: the active control component of an installer-made Strata
    (active_control_dir), else the install's own sources (0.2.16 separates them from user configs in the install root)."""
    return active_control_dir(root) or _own_source_dir(root)


def _is_strata_root(p: Path) -> bool:
    try:
        return (_own_source_dir(p) / "setup.py").is_file()
    except OSError:
        return False


def _official_data_dirs(environ=None) -> list[Path]:
    """Where the official installer puts Strata: $STRATA_DATA_DIR, else the per-user default (install.ps1 / install.sh)."""
    environ = os.environ if environ is None else environ
    out = []
    if environ.get("STRATA_DATA_DIR"):
        out.append(Path(environ["STRATA_DATA_DIR"]).expanduser())
    if os.name == "nt":
        if environ.get("LOCALAPPDATA"):
            out.append(Path(environ["LOCALAPPDATA"]) / "Strata")
    else:
        out.append(Path(environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser() / "strata")
    return out


def _path_roots(environ=None) -> list[Path]:
    """The install roots of every `strata` launcher on PATH (<root>/bin/strata[.cmd] or <root>/strata[.cmd]),
    in PATH order.  A stale shim whose folder holds no Strata is skipped by the caller's check."""
    environ = os.environ if environ is None else environ
    names = ("strata.cmd", "strata.bat", "strata") if os.name == "nt" else ("strata",)
    out = []
    for entry in (environ.get("PATH") or "").split(os.pathsep):
        if not entry.strip():
            continue
        d = Path(entry.strip().strip('"')).expanduser()
        try:
            if not any((d / n).is_file() for n in names):
                continue
        except OSError:
            continue
        out += [d, d.parent]                                    # the launcher's folder, then its parent (bin/..)
    return out


def detect_strata_root(environ=None) -> tuple[Path | None, str]:
    """Find the Strata install this manager drives, without any setting.  Returns (root, how it was found).

    Order: STRATA_ROOT (environment or manager.env) when it holds a Strata; the official installer's folder
    (<STRATA_DATA_DIR or %LOCALAPPDATA%\\Strata>/terminal/current); the folder of a `strata` launcher on PATH."""
    cfg = load() if environ is None else {**DEFAULTS, **{k: environ.get(k, "") for k in KEYS}}
    explicit = (cfg.get("STRATA_ROOT") or "").strip()
    if explicit:
        p = Path(explicit).expanduser()
        if _is_strata_root(p):
            return p.resolve(), "STRATA_ROOT"
    for data in _official_data_dirs(environ):
        p = data / "terminal" / "current"
        if _is_strata_root(p):
            return p.resolve(), f"official install ({data})"
    for p in _path_roots(environ):
        if _is_strata_root(p):
            return p.resolve(), "strata on PATH"
    return None, ""


def strata_root() -> Path:
    """The Strata install this manager manages: found automatically (detect_strata_root), STRATA_ROOT overrides."""
    root, _how = detect_strata_root()
    if root is None:
        explicit = load()["STRATA_ROOT"].strip()
        told = f"STRATA_ROOT={explicit} holds no Strata (no setup.py); " if explicit else ""
        raise RuntimeError(
            f"{told}no Strata install found. Install it (irm .../install.ps1 | iex), "
            f"or set STRATA_ROOT in {ENV_FILE} to its folder.")
    return root


def _is_official_install(root: Path) -> bool:
    """An installer-made Terminal (bundled python/ and bin/), not a source checkout with its own components/ folder."""
    return (Path(root) / "python").is_dir() and (Path(root) / "bin").is_dir()


def manager_port() -> int:
    try:
        return int(load()["MANAGER_PORT"])
    except (TypeError, ValueError):
        return DEFAULT_PORT


def strata_api() -> str:
    return load()["STRATA_API"] or DEFAULT_API


def components_dir() -> Path:
    """Strata's component folder (the engine packages and components/.updates/state.json).

    STRATA_COMPONENTS_DIR (environment or manager.env) wins, as it does for Strata itself
    (strata_control/engine_component.py components_dir).  Otherwise an official install uses Strata's own
    per-user default and a source checkout its own components/ folder."""
    return _components_for(None)


def _components_for(root: Path | None) -> Path:
    """components_dir() for this install root (None: the one strata_root() finds)."""
    value = load().get("STRATA_COMPONENTS_DIR", "").strip()
    if value:
        return Path(value).expanduser()
    root = strata_root() if root is None else Path(root)
    if _is_official_install(root):
        if os.name == "nt":
            return Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")) / "Strata" / "components"
        return Path(os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")) / "strata" / "components"
    return root / "components"


def profiles_dir() -> Path:
    """Your own launch profiles (STRATA_TUI_PROFILES)."""
    return Path(load().get("STRATA_TUI_PROFILES", "").strip() or DEFAULT_PROFILES).expanduser()


def state_dir() -> Path:
    """The TUI's generated run configs, engine logs and remembered engine version (STRATA_TUI_STATE)."""
    return Path(load().get("STRATA_TUI_STATE", "").strip() or DEFAULT_STATE).expanduser()


def verified_dir() -> Path:
    """The read-only copy of the verified settings (STRATA_TUI_VERIFIED; default: beside the profiles folder)."""
    value = load().get("STRATA_TUI_VERIFIED", "").strip() if "STRATA_TUI_VERIFIED" in KEYS else ""
    return Path(value).expanduser() if value else profiles_dir().parent / "verified"
