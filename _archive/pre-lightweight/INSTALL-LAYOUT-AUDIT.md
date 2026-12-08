# Strata installation audit — 2026-10-26

## Applied
- User environment STRATA_COMPONENTS_DIR = C:\AI\Runtime\Strata\components (read back and verified).
- Created that directory. Control's components_dir() returned this exact path.
- Added the same variable to manager.env (STRATA-TUI.bat exports its entries).
- Added STRATA-OFFICIAL.cmd: invokes the existing source checkout/venv with explicit component root; passes CLI arguments unchanged.
- Previous manager.env and STRATA-TUI.bat copied to C:\AI\Backups\Strata-layout-20261026.
- No AppData cleanup, engine installation, model download, server stop, or DeepSeek config modification performed.

## Scope and restart
Existing terminals/apps do not automatically receive changed user environment. Reopen them, or use STRATA-OFFICIAL.cmd. A process with its own STRATA_COMPONENTS_DIR or an explicit --components-dir may override the user environment. This is a supported directory setting, not an OS-level write prohibition.

Official updater source: Runtime\Strata\strata_control\updater.py; CLI: strata_cli\update_cmd.py. Both Qwen engine and Control updates use the component root; updater work is under <components>/.updates. The Terminal bootstrap installer separately uses STRATA_DATA_DIR and otherwise defaults to AppData; STRATA_COMPONENTS_DIR alone does not relocate that bootstrap installer. No separately installed Terminal command was found on this session's PATH.

Do not globally change LOCALAPPDATA. Runtime state and profiles have separate location rules; existing AppData launch/runtime/profiles were intentionally left in place to preserve the active environment.

## Qwen 0.1.50 failure
Original 0.1.50 test log/package was not found in the inspected locations; the user has removed the former AppData components directory. Exact historical failure cannot be conclusively recovered.

Verified current automatic selection by calling updater.discover_run_config():
C:\AI\Runtime\Strata\strata-deepseek-v4.1-flash-ist-das-1.75bpw.json

updater.py default_test_start replaces cfg['exe'] with component:strata-engine while keeping the selected model args. discover_run_config does not filter by Qwen versus DeepSeek family. Thus a Qwen engine test must explicitly supply --model-config pointing to a verified Qwen run config; do not use the currently auto-selected DeepSeek config. This confirms current wrong-model selection, not the exact historical failure.

Historical Qwen config preserved in Backups\Strata-upgrade-20261024-093609\Strata\strata-iq3_s.json. It points to E:\Model\IQ3_S first GGUF shard via --native, second shard via --ple-gguf, E:\Model\packs\iq3_s and E:\Model\mtp\rt. Both GGUF shards and the pack/MTP directories exist. This historical config also refers to the old engine directory and an expert-profile file: do not blindly restore it as a production config. Prepare a separate Qwen test config and validate all referenced files first. No actual GPU test performed, to avoid disrupting DeepSeek or downloading anything.

## Previously downloaded archive
Found:
C:\AI\Backups\Strata-upgrade-20261024-093609\Strata\engine-feed\.updates\partial\59833d875b2f3807.part
Bytes: 580428476
SHA256: 59833d875b2f3807791533f5dd077a0cb0ed08d4c1cab3136ad2ceb165871cd1
Manifest: engine 0.1.47 windows-x86_64 cuda13, NOT 0.1.50.
All six manifest-listed file sizes and SHA256 hashes passed a streaming archive check. No extraction or execution performed. Signature authenticity was not independently verified in this audit. It is a structurally intact historical package; preserve it, but it cannot substitute for 0.1.50. Another archived feed lists a 581299508-byte package as 0.1.48; do not identify archives by rounded MB size alone.

## Preserved
DeepSeek 0.1.51 engine-dsv41, original JSON including 81920 context/dspark settings, model directories on E:, all historical backups, profiles and runtime state remain untouched.
