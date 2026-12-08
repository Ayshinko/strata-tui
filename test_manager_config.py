"""manager_config finds the Strata install by itself (detect_strata_root) and picks the components folder Strata uses."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import manager_config as M


def make_install(root: Path, *, official: bool) -> Path:
    """A minimal Strata install: setup.py (what makes it a Strata), plus python/ and bin/ for an installer-made one."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "setup.py").write_text("", encoding="utf-8")
    if official:
        (root / "python").mkdir(exist_ok=True)
        (root / "bin").mkdir(exist_ok=True)
        (root / "bin" / ("strata.cmd" if os.name == "nt" else "strata")).write_text("", encoding="utf-8")
    return root


class DetectRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def env(self, **kw):
        base = {"PATH": "", "LOCALAPPDATA": str(self.d / "nolocal"), "XDG_DATA_HOME": str(self.d / "noxdg")}
        base.update(kw)
        return base

    def test_strata_data_dir_terminal_current_is_found(self):
        root = make_install(self.d / "E" / "strata" / "terminal" / "current", official=True)
        got, how = M.detect_strata_root(self.env(STRATA_DATA_DIR=str(self.d / "E" / "strata")))
        self.assertEqual(got, root.resolve())
        self.assertIn("official install", how)

    def test_the_per_user_default_folder_is_found(self):
        if os.name == "nt":
            root = make_install(self.d / "local" / "Strata" / "terminal" / "current", official=True)
            env = self.env(LOCALAPPDATA=str(self.d / "local"))
        else:
            root = make_install(self.d / "xdg" / "strata" / "terminal" / "current", official=True)
            env = self.env(XDG_DATA_HOME=str(self.d / "xdg"))
        self.assertEqual(M.detect_strata_root(env)[0], root.resolve())

    def test_a_strata_on_path_is_found_and_a_stale_shim_is_skipped(self):
        stale = self.d / "tools"                         # a shim whose folder (and parent) hold no Strata
        stale.mkdir()
        (stale / ("strata.cmd" if os.name == "nt" else "strata")).write_text("", encoding="utf-8")
        root = make_install(self.d / "elsewhere" / "current", official=True)
        env = self.env(PATH=os.pathsep.join([str(stale), str(root / "bin")]))
        got, how = M.detect_strata_root(env)
        self.assertEqual(got, root.resolve())
        self.assertEqual(how, "strata on PATH")

    def test_strata_root_wins_when_it_holds_a_strata(self):
        mine = make_install(self.d / "checkout", official=False)
        make_install(self.d / "E" / "strata" / "terminal" / "current", official=True)
        got, how = M.detect_strata_root(self.env(STRATA_ROOT=str(mine), STRATA_DATA_DIR=str(self.d / "E" / "strata")))
        self.assertEqual((got, how), (mine.resolve(), "STRATA_ROOT"))

    def test_a_stale_strata_root_falls_back_to_the_install(self):
        root = make_install(self.d / "E" / "strata" / "terminal" / "current", official=True)
        got, _ = M.detect_strata_root(self.env(STRATA_ROOT=str(self.d / "deleted"), STRATA_DATA_DIR=str(self.d / "E" / "strata")))
        self.assertEqual(got, root.resolve())

    def test_a_0_2_16_checkout_with_terminal_subfolder_counts(self):
        root = self.d / "checkout"
        make_install(root / "terminal", official=False)
        self.assertEqual(M.detect_strata_root(self.env(STRATA_ROOT=str(root)))[0], root.resolve())

    def test_nothing_found(self):
        self.assertEqual(M.detect_strata_root(self.env()), (None, ""))


class ComponentsDir(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def run_with(self, root: Path, **env):
        with mock.patch.object(M, "load", return_value={**M.DEFAULTS, "STRATA_COMPONENTS_DIR": env.pop("comp", "")}), \
             mock.patch.object(M, "strata_root", return_value=root), \
             mock.patch.dict(os.environ, env):
            return M.components_dir()

    def test_an_explicit_folder_wins(self):
        root = make_install(self.d / "r", official=True)
        self.assertEqual(self.run_with(root, comp=str(self.d / "c")), self.d / "c")

    def test_an_official_install_uses_strata_s_per_user_default(self):
        root = make_install(self.d / "r", official=True)
        if os.name == "nt":
            self.assertEqual(self.run_with(root, LOCALAPPDATA=str(self.d / "L")), self.d / "L" / "Strata" / "components")
        else:
            self.assertEqual(self.run_with(root, XDG_DATA_HOME=str(self.d / "X")), self.d / "X" / "strata" / "components")

    def test_a_source_checkout_uses_its_own_folder(self):
        root = make_install(self.d / "r", official=False)
        self.assertEqual(self.run_with(root), root / "components")


class SourceDir(unittest.TestCase):
    """The setup.py / serve the manager runs: the ACTIVE control component of an installer-made Strata (what Strata's own
    Terminal hands its commands to), else the install's own sources; finding the install itself is unchanged."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.data = self.d / "E" / "strata"
        self.root = make_install(self.data / "terminal" / "0.1.66", official=True)
        self.control = self.data / "components" / "control"

    def tearDown(self):
        self.tmp.cleanup()

    def control_version(self, ver: str, *, active: bool = True, server: bool = True) -> Path:
        folder = self.control / ver
        make_install(folder, official=True)
        if server:
            (folder / "serve").mkdir(parents=True, exist_ok=True)
            (folder / "serve" / "server.py").write_text("", encoding="utf-8")
        if active:
            (self.control / "active.json").write_text(json.dumps({"version": ver, "folder": ver}), encoding="utf-8")
        return folder

    def source(self, comp=""):
        with mock.patch.object(M, "load", return_value={**M.DEFAULTS, "STRATA_COMPONENTS_DIR": comp}), \
             mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.d / "nolocal"), "XDG_DATA_HOME": str(self.d / "noxdg")}):
            return M.source_dir(self.root)

    def test_the_active_control_component_is_used(self):
        self.control_version("0.1.74")
        want = self.control_version("0.1.74.2")
        self.assertEqual(self.source(), want)                                     # <data>/terminal/<ver> -> <data>/components
        self.assertEqual(self.source(comp=str(self.data / "components")), want)   # STRATA_COMPONENTS_DIR

    def test_without_an_active_control_the_install_s_own_sources_stay(self):
        self.assertEqual(self.source(), self.root)
        self.control_version("0.1.74", server=False)                              # no serve/server.py: not a usable control
        self.assertEqual(self.source(), self.root)
        (self.control / "active.json").write_text("not json", encoding="utf-8")
        self.assertEqual(self.source(), self.root)

    def test_a_source_checkout_keeps_its_own_sources(self):
        checkout = make_install(self.d / "checkout", official=False)
        self.control_version("0.1.74.2")
        with mock.patch.object(M, "load", return_value={**M.DEFAULTS, "STRATA_COMPONENTS_DIR": str(self.data / "components")}):
            self.assertEqual(M.source_dir(checkout), checkout)

    def test_finding_the_install_is_unchanged(self):
        self.control_version("0.1.74.2")
        env = {"PATH": "", "LOCALAPPDATA": str(self.d / "nolocal"), "XDG_DATA_HOME": str(self.d / "noxdg"),
               "STRATA_DATA_DIR": str(self.data)}
        current = make_install(self.data / "terminal" / "current", official=True)
        self.assertEqual(M.detect_strata_root(env)[0], current.resolve())


if __name__ == "__main__":
    unittest.main()
