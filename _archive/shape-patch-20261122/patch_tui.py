"""Adds the shape-engine profiles (Hy4-Flash, Inkling-2-Mini) to STRATA-TUI.py and profiles.py. Every replacement must
match exactly once, or nothing is written."""
import sys
from pathlib import Path

root = Path(sys.argv[1])


def patch(name, pairs):
    p = root / name
    text = p.read_bytes().decode("utf-8")
    crlf = text.count("\r\n") > text.count("\n") // 2
    for old, new in pairs:
        if crlf:
            old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
        n = text.count(old)
        if n != 1:
            raise SystemExit(f"{name}: expected 1 match, found {n}:\n{old[:200]}")
        text = text.replace(old, new)
    return p, text


SHAPE_BLOCK = r'''
# ---------------------------------------------------------------------------
# shape engines (Hy4-Flash, Inkling-2-Mini; shape_profiles.py): the official `strata launch` writes their run config into
# the install folder, and only the active control component's server.py starts them.  A shape profile points at that
# config and keeps only what you changed.

import shape_profiles as _shape     # noqa: E402


def shape_install_dirs() -> list[Path]:
    out: list[Path] = []
    for d in (setup_install_dir(), ROOT.parent.parent / "install"):
        try:
            if d.is_dir() and all(d.resolve() != x.resolve() for x in out):
                out.append(d)
        except OSError:
            pass
    return out


def shape_item(path: Path, prof: dict | None, problem: str = "") -> Item:
    pid = _prof.profile_id(path)
    run_path, engine_log = profile_run_paths(pid)
    if prof is None:
        return Item(kind="shape", title=f"[profile] {pid}", status="BROKEN", path=run_path,
                    reason=f"{path.name}: {problem}", profile_path=path)
    missing = _shape.missing(prof, COMPONENTS_DIR)
    cfg = None
    if not missing:
        try:
            base = _shape._read(Path(prof["base"]))
            cfg = _shape.run_config(prof, base, log_path=engine_log,
                                    control=_shape.control_dir(base, COMPONENTS_DIR))
        except (OSError, ValueError) as e:
            missing = [str(e)]
    reason = ("missing " + "; ".join(missing)) if missing else \
        f"{path}  ·  official config {Path(prof['base']).name}  ·  E settings  ·  Del moves it to _deleted"
    return Item(kind="shape", title=f"[profile] {prof['name']}", status="BROKEN" if missing else "READY",
                path=run_path, cfg=cfg, reason=reason, profile_path=path, profile=prof)


def shape_items() -> list[Item]:
    try:
        made = _shape.seed(PROFILES_DIR, STATE_DIR, _shape.find_bases(shape_install_dirs()))
        for p in made:
            append_log(f"Shape profile made for an official config: {p}")
    except OSError:
        pass
    return [shape_item(p, prof, problem) for p, prof, problem in _shape.list_profiles(PROFILES_DIR)]


def shape_header_lines(item: Item) -> list[str]:
    cfg = item.cfg or {}
    ctx = _shape.arg_value(cfg.get("args") or [], "--max-context")
    lines = [_label("Engine:", f"{cfg.get('exe', '?')}  ·  control {Path(cfg['cwd']).name if cfg.get('cwd') else '?'}")]
    lines.append(_label("Context:", ctx_label(int(ctx)) if ctx and ctx.isdigit() else "engine default"))
    env = cfg.get("env") or {}
    if env:
        lines.append(_label("Environment:", "  ".join(f"{k}={v}" for k, v in env.items())))
    return lines


def start_shape(item: Item) -> None:
    if item.status != "READY" or not item.cfg:
        log_page("ERROR", item.reason, sources=[])
        return
    port = cfg_port(item.cfg)
    live = health(port)
    if live:
        actual = live.get("model") or "unknown"
        log_page("ERROR" if actual != item.cfg.get("model_name") else "RUNNING",
                 f":{port} is already serving {actual}; stop it first (X) to start this profile", port)
        return
    try:
        write_run_config(item)
    except OSError as e:
        log_page("ERROR", f"run config not written: {e}", port)
        return
    append_log(f"Shape profile {item.profile_path} -> {item.path} (engine {item.cfg.get('exe')}, "
               f"control {item.cfg.get('cwd')}, args {' '.join(map(str, item.cfg.get('args') or []))}, "
               f"env {item.cfg.get('env') or {}})")
    runner = LoadRunner(item)
    log_page("LOADING", item.cfg.get("model_name") or item.title, port,
             extra=f"profile {_prof.profile_id(item.profile_path)} · control {Path(item.cfg['cwd']).name}",
             sources=[LOG_FILE, Path(item.cfg["log"])], active=runner.alive, finished=runner.finish,
             banner=f"==== MODEL READY · http://127.0.0.1:{port} ====", scroll=True,
             header=model_header([item], 0, default_model_root()))


def shape_settings_page(path: Path) -> None:
    """The settings of a shape profile: each option shows its value and whether it is yours or the official config's."""
    try:
        prof = _shape.load(path)
        base = _shape._read(Path(prof["base"]))
    except (OSError, ValueError) as e:
        log_page("ERROR", f"{path.name}: {e}", sources=[])
        return
    opts = _shape.options(prof["shape"])
    saved = json.dumps(prof["values"], sort_keys=True)
    pos, notice = 0, ""
    request_clear()
    while True:
        width = max(60, shutil.get_terminal_size((120, 40)).columns - 2)
        eff = _shape.effective(prof, base)
        dirty = json.dumps(prof["values"], sort_keys=True) != saved
        control = _shape.control_dir(base, COMPONENTS_DIR)
        rows = [BOLD + f"Settings · {prof['name']}" + RESET + (f"  {YELLOW}(not saved){RESET}" if dirty else ""),
                DIM + f"Profile: {path}" + RESET,
                DIM + f"Official config: {prof['base']} (never written)" + RESET,
                DIM + f"Engine: {base.get('exe')}  ·  control: {control or '?'}" + RESET, ""]
        for i, o in enumerate(opts):
            val, who = eff[o["key"]]
            shown = val if val is not None else "(engine default)"
            tag = (CYAN + "yours" + RESET) if who == "profile" else (DIM + "official" + RESET)
            guess = "" if o["sure"] else f"  {DIM}(guessed){RESET}"
            sel = BOLD if i == pos else ""
            rows.append(f"{sel}{'>' if i == pos else ' '} {o['label']:<22}{RESET} {shown:<18} {tag}{guess}")
        o = opts[pos]
        rows += ["", DIM + "  " + o["help"] + RESET]
        if not o["sure"]:
            rows.append(YELLOW + "  The engine has no help text for this variable: its meaning is guessed from its name. "
                        "Change one thing at a time and compare." + RESET)
        if notice:
            rows += ["", CYAN + "  " + notice + RESET]
        rows += ["", "↑/↓ Select   ←/→ Change   Enter Type a value   - Back to official   R All back to official",
                 "S Save   L Save and launch   Esc Back"]
        paint("\n".join(cell_clip(r, width) for r in rows) + "\n")
        key = read_key() or ""
        k = key.lower()
        notice = ""
        if k == "up":
            pos = (pos - 1) % len(opts)
        elif k == "down":
            pos = (pos + 1) % len(opts)
        elif k in ("left", "right") and o["kind"] == "choice":
            ch = o["choices"]
            cur = eff[o["key"]][0]
            i = ch.index(cur) if cur in ch else (-1 if k == "right" else 0)
            prof["values"][o["key"]] = ch[(i + (1 if k == "right" else -1)) % len(ch)]
        elif k == "enter":
            sys.stdout.write("\n")
            typed = text_input(f"{o['label']} (Enter empty or Esc keeps it): ", max_len=40)
            request_clear()
            typed = (typed or "").strip()
            if typed:
                trial = json.loads(json.dumps(prof))
                trial["values"][o["key"]] = typed
                try:
                    _shape.validate(trial)
                    prof = trial
                except _shape.ShapeProfileError as e:
                    notice = f"not changed: {e}"
        elif key == "-":
            prof["values"].pop(o["key"], None)
        elif k == "r":
            prof["values"] = {}
        elif k in ("s", "l"):
            try:
                _shape.save(path, prof)
            except (OSError, ValueError) as e:
                notice = f"not saved: {e}"
                continue
            saved = json.dumps(prof["values"], sort_keys=True)
            append_log(f"Shape profile {path} saved: {prof['values']}")
            if k == "l":
                request_clear()
                start_shape(shape_item(path, prof))
                return
            notice = f"saved {path.name}"
        elif k in ("esc", "q", "b"):
            if dirty and not confirm_text("Leave without saving?", "Your changes on this page are not saved. Leave anyway?"):
                request_clear()
                continue
            return


def rename_shape(item: Item) -> str:
    path = item.profile_path
    if item.profile is None:
        return f"{path.name} cannot be read, so it cannot be renamed: {item.reason}"
    old = item.profile.get("name", path.stem)
    sys.stdout.write("\n")
    typed = text_input(f"New name for \"{old}\" (Enter empty or Esc cancels): ", max_len=120)
    request_clear()
    new = (typed or "").strip()
    if not new or new == old:
        return "name not changed"
    prof = dict(item.profile, name=new)
    try:
        _shape.save(path, prof)
    except (OSError, ValueError) as e:
        return f"not renamed: {e}"
    append_log(f"Shape profile {path} renamed: {old!r} -> {new!r}")
    return f"renamed \"{old}\" to \"{new}\""


def choose_model_action(item: Item) -> str | None:'''

tui_pairs = [
    # Item: no change needed (kind is free text)
    # start_item: the shape kind starts with the active control component's own python and server.py
    ('    if item.kind not in ("config", "profile") or item.status != "READY" or not item.cfg:',
     '    if item.kind not in ("config", "profile", "shape") or item.status != "READY" or not item.cfg:'),
    ('''    cmd = [
        normal_python(),
        str(SOURCE / "serve" / "server.py"),
        "--engine", "strata",
        "--config", str(item.path),
        "--port", str(port),
    ]

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    kwargs = dict(cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT, env=env)
    if item.kind == "profile":''',
     '''    if item.kind == "shape":
        # Hy4 / Inkling: only the active control component knows these engines (shape_profiles.control_dir)
        cmd = _shape.launch_command(Path(item.cfg["cwd"]), item.path, port)
        run_cwd = str(item.cfg["cwd"])
    else:
        cmd = [
            normal_python(),
            str(SOURCE / "serve" / "server.py"),
            "--engine", "strata",
            "--config", str(item.path),
            "--port", str(port),
        ]
        run_cwd = str(ROOT)

    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    kwargs = dict(cwd=run_cwd, stdout=log, stderr=subprocess.STDOUT, env=env)
    if item.kind in ("profile", "shape"):'''),
    # menu head
    ('''    if cur is not None and cur.kind == "profile":
        out.append(_label("Drafter (profile):", drafter_text(cur.profile)))''',
     '''    if cur is not None and cur.kind == "profile":
        out.append(_label("Drafter (profile):", drafter_text(cur.profile)))
    elif cur is not None and cur.kind == "shape" and cur.cfg:
        out.append(_label("Drafter (profile):", str(cur.cfg.get("drafting") or "engine default")))'''),
    ('''        lines.extend(close_retry_lines(selected.profile))
    lines.append(_label("Model folder:", str(model_root)))''',
     '''        lines.extend(close_retry_lines(selected.profile))
    elif selected is not None and selected.kind == "shape" and selected.cfg:
        lines.extend(shape_header_lines(selected))
    lines.append(_label("Model folder:", str(model_root)))'''),
    ("""            source = {'profile': 'PROFILE', 'config': 'MODEL',""",
     """            source = {'profile': 'PROFILE', 'shape': 'PROFILE', 'config': 'MODEL',"""),
    # list
    ('''    return [profile_item(p, prof, problem) for p, prof, problem in _prof.list_profiles(PROFILES_DIR)
            if not _protected_model_missing(p, prof)]''',
     '''    return [profile_item(p, prof, problem) for p, prof, problem in _prof.list_profiles(PROFILES_DIR)
            if not _protected_model_missing(p, prof)] + shape_items()'''),
    # delete / rename
    ('''    if item is None or item.kind != "profile" or item.profile_path is None:
        return "Del deletes a profile: select a [profile] row first"''',
     '''    if item is None or item.kind not in ("profile", "shape") or item.profile_path is None:
        return "Del deletes a profile: select a [profile] row first"'''),
    ('''    if item is None or item.kind != "profile" or item.profile_path is None:
        return "N renames a profile: select a [profile] row first"
    path = item.profile_path''',
     '''    if item is None or item.kind not in ("profile", "shape") or item.profile_path is None:
        return "N renames a profile: select a [profile] row first"
    if item.kind == "shape":
        return rename_shape(item)
    path = item.profile_path'''),
    # the shape functions, before the action chooser
    ("\ndef choose_model_action(item: Item) -> str | None:", SHAPE_BLOCK),
    # main: Enter
    ('''            if ((item.kind == "profile" and item.profile is not None)
                    or (item.kind == "config" and item.status == "READY")):
                action = choose_model_action(item)
                request_clear()
                if action is None:
                    continue
                if item.kind == "config":''',
     '''            if ((item.kind in ("profile", "shape") and item.profile is not None)
                    or (item.kind == "config" and item.status == "READY")):
                action = choose_model_action(item)
                request_clear()
                if action is None:
                    continue
                if item.kind == "shape":
                    if action == "launch":
                        start_shape(item)
                    else:
                        shape_settings_page(item.profile_path)
                elif item.kind == "config":'''),
    # main: L / E
    ('''            if cur is not None and cur.kind == "profile" and cur.profile is not None:
                if key == "l":''',
     '''            if cur is not None and cur.kind == "shape" and cur.profile is not None:
                if key == "l":
                    start_shape(cur)
                else:
                    shape_settings_page(cur.profile_path)
                items, unsupported_count = all_items(model_root, show_unsupported)
            elif cur is not None and cur.kind == "profile" and cur.profile is not None:
                if key == "l":'''),
]

prof_pairs = [
    ('''    for p in files:
        try:
            prof = load(p)
            out.append((p, prof, ""))''',
     '''    for p in files:
        try:
            if json.loads(p.read_text(encoding="utf-8")).get("schema") == "strata-tui.shape-profile/1":
                continue                       # Hy4 / Inkling: shape_profiles.py reads these
        except (OSError, ValueError, AttributeError):
            pass
        try:
            prof = load(p)
            out.append((p, prof, ""))'''),
]

results = [patch("STRATA-TUI.py", tui_pairs), patch("profiles.py", prof_pairs)]
for p, text in results:
    p.write_bytes(text.encode("utf-8"))
    print("patched", p.name)
