# STRATA-TUI

A lightweight terminal companion for the installed Strata checkout. It uses Python's standard library and Strata's own preparation and serving tools. It runs no extra web server or proxy.

## Use

Run `STRATA-TUI.bat`. The home screen shows saved profiles first, followed by downloaded/prepared models. Internal Strata configs are implementation details and appear as MODEL rows.

- Select a PREPARE model and press Enter to prepare its files using official setup.
- Select a READY model or a saved PROFILE and press Enter to open its action menu. Launch is selected by default, so pressing Enter again launches it. Select Settings to edit its launch options.
- Press Enter to edit an option. S saves the settings for future launches. L launches with the values currently on screen, including unsaved changes.
- During startup, the profile information stays at the top and logs scroll below it. Use ↑/↓ or PgUp/PgDn to read earlier lines, then press End to follow new output again. Esc goes back, and C opens chat once the server is ready.
- A saves a named PROFILE shortcut, which appears on the home screen.
- Esc returns to the model list; unsaved changes require confirmation before discarding.
- On the home screen, L launches the selected PROFILE with its saved settings.
- N renames a saved profile. Del moves it into the profiles folder's `_deleted` directory.
- R refreshes the model list. F chooses the model folder. U toggles unsupported files.
- X stops the service owned by this TUI. C opens Strata chat; M opens Strata's monitor.

The model working draft is reused on future visits. Saving a PROFILE is optional. Model weights and prepared packs are managed by Strata.

## Supported models

The installed Strata catalog controls model support and preparation. The retired DeepSeek-specific UI and Benchmark feature have been removed. Unsupported raw files can still be displayed with U; their presence does not imply that the installed engine can run them.

Custom model identity handling remains for existing tuned models. Engine integrity and header checks remain cached and are invalidated when relevant files change.

## Files and maintenance

The Strata install is found automatically (the official installer's folder, or a `strata` on PATH); `manager.env` can override the Strata install, components, state and profile locations. `profiles.py`, `settings_spec.py` and `official_env.py` preserve saved parameters and interpret the installed Strata defaults.

Working drafts live in the configured state directory under `model-drafts`, one per installed model record. At startup, drafts unused for 30 days are removed; the draft recorded for a running service is retained. Saved profiles are not subject to this cleanup.

The companion log rotates after 2 MiB; one previous file, `strata-tui.log.1`, is retained. Rotation is best effort if a running process holds the log open. Engine logs and user benchmark history from earlier versions are not modified.

Historical local source backups and installation audit files are archived under `_archive/pre-lightweight`. They can be moved back manually if needed. The archive is not imported or scanned by the launcher.

## Updates and checks

`UPDATE.ps1` updates the companion checkout; official Strata updates remain separate. Existing model/config paths and profile options should be preserved across updates.

Run the isolated regression suite:

```powershell
$env:PYTHONIOENCODING='utf-8'
& C:\AI\Runtime\Strata\.venv\Scripts\python.exe run_tests.py
```

The runner isolates profile and state writes in temporary directories and checks that the real user settings file is unchanged. Tests for the removed legacy UI are retired; current model settings, preparation, loader failure handling, profile persistence, process identity, and caches remain covered.
