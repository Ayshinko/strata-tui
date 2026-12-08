@echo off
setlocal
rem Explicit component root also works in terminals opened before the user env change.
set "STRATA_COMPONENTS_DIR=C:\AI\Runtime\Strata\components"
cd /d "C:\AI\Runtime\Strata"
"C:\AI\Runtime\Strata\.venv\Scripts\python.exe" "C:\AI\Runtime\Strata\strata.py" %*
exit /b %errorlevel%
