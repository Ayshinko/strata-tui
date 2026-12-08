@echo off
rem STRATA-TUI - lightweight terminal controls for Strata. Does not modify Strata source.
setlocal
cd /d "%~dp0"

rem eol=# skips comment lines (the old !line! test needed delayed expansion, which was never enabled)
if exist "%~dp0manager.env" for /f "usebackq eol=# tokens=1,* delims==" %%A in ("%~dp0manager.env") do set "%%A=%%B"

rem a console python is required here (the TUI owns the terminal). The Strata install is found the same way
rem manager_config.detect_strata_root does: STRATA_ROOT if set, the official installer's folder
rem (STRATA_DATA_DIR or %LOCALAPPDATA%\Strata, \terminal\current), then a `strata` launcher on PATH.
rem In each: a source checkout's .venv first, then the Python an official install ships (<root>\python).
set "PY="
if defined STRATA_ROOT call :try "%STRATA_ROOT%"
if not defined PY if defined STRATA_DATA_DIR call :try "%STRATA_DATA_DIR%\terminal\current"
if not defined PY if defined LOCALAPPDATA call :try "%LOCALAPPDATA%\Strata\terminal\current"
if not defined PY for /f "delims=" %%P in ('where strata.cmd 2^>nul') do if not defined PY call :try "%%~dpP.."
if defined PY goto run
where py.exe >nul 2>nul
if not errorlevel 1 set "PY=py -3" & goto run
where python.exe >nul 2>nul
if not errorlevel 1 set "PY=python" & goto run
echo  No Strata install and no Python 3.10+ found. Install Strata first:
echo    irm https://github.com/Niko1221/Strata/releases/latest/download/install.ps1 ^| iex
pause
exit /b 1

:run
%PY% "%~dp0STRATA-TUI.py" %*
exit /b %errorlevel%

:try
if exist "%~f1\.venv\Scripts\python.exe" set "PY="%~f1\.venv\Scripts\python.exe"" & exit /b 0
if exist "%~f1\python\python.exe" set "PY="%~f1\python\python.exe"" & exit /b 0
exit /b 0
