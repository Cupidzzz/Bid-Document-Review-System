@echo off
rem ============================================================
rem start_server.cmd -- start the review server (port 8767) and SHOW the banner
rem
rem What this window shows:
rem   1) the wake target that will actually be used (binding file wins)
rem   2) whether 8767 is already in use (then it refuses; stop it first)
rem   3) after start: the new banner lines from today's log, or the error
rem
rem The server itself runs in a separate minimized window;
rem logs go to log\server_YYYYMMDD.log (one file per day, server.py switches at midnight,
rem rolls to _2, _3 ... above 30 MB). The old single server.out.log is no longer written.
rem
rem usage: start_server.cmd
rem stop : stop_server.cmd   (or close the minimized window)
rem ============================================================
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem Clear hostile Python env vars: a wrong PYTHONHOME/PYTHONPATH is a classic
rem cause of 0xc0000142 (merged from the old launcher script).
set "PYTHONHOME="
set "PYTHONPATH="
set "PYTHONSTARTUP="
set "PYTHONEXECUTABLE="
rem ENABLE_WAKE=1: clicking start-review in the UI really wakes the review session;
rem set 0 to only enqueue the task without waking (debug / manual mode).
if not defined ENABLE_WAKE set "ENABLE_WAKE=1"
rem Auto-create a dedicated session per project on first review (v1.3.0+).
rem The session is registered under the review workspace and pinned (v1.5.0).
rem Set ENABLE_AUTO_SESSION=0 to keep using the single default session.
rem ENABLE_AUTO_SESSION=1: a project first review auto-creates a dedicated session,
rem registered under the review workspace and pinned; set 0 for the default session.
if not defined ENABLE_AUTO_SESSION set "ENABLE_AUTO_SESSION=1"
rem OpenVINO backend: 12-page A/B = 4.34s/page -> 1.54s/page (2.82x), identical text.
rem Override with: set OCR_ENGINE=onnxruntime
rem OCR defaults to OpenVINO, about 2.8x faster than ONNX Runtime, identical text.
rem To fall back: set OCR_ENGINE=onnxruntime first, then run this script.
rem Note: switching engine invalidates the OCR cache and re-runs recognition.
if not defined OCR_ENGINE set "OCR_ENGINE=openvino"
rem Server output stays UTF-8 regardless of console code page
rem Force Python output to UTF-8 to avoid log mojibake across code pages.
if not defined PYTHONIOENCODING set "PYTHONIOENCODING=utf-8"
rem ==== agent backend (edit here; do NOT set only in cmd, lost on restart) ====
rem AGENT_BACKEND: dsh (default, unchanged) or hermes (Hermes CLI -z oneshot)
rem HERMES_PROFILE: Hermes backend profile, e.g. mr-d (only used when backend=hermes)
rem DSH_WEB_URL: DSH backend port. DSH port changes on restart -- check the DSH Web GUI URL and update here.
if not defined AGENT_BACKEND set "AGENT_BACKEND=dsh"
if not defined HERMES_PROFILE set "HERMES_PROFILE=mr-d"
if not defined DSH_WEB_URL set "DSH_WEB_URL=http://127.0.0.1:62663"
set "PY=python"
rem python must be on PATH (public version)

rem --- 1) wake target ---
rem --- 1) print which session the wake will target (binding file wins) ---
"%PY%" ops\_start_check.py wake

rem --- 2) already running? ---
rem --- 2) check if 8767 is already in use; refuse to avoid two instances ---
"%PY%" ops\_start_check.py port
if errorlevel 2 goto :check_fail
if errorlevel 1 goto :launch
echo.
echo [STOP] 8767 is already in use -- another instance is running.
echo        To restart: run stop_server.cmd first, then this script again.
echo.
pause
exit /b 1

:check_fail
echo.
echo [STOP] port check failed (exit %errorlevel%) -- is Python available?
echo.
pause
exit /b 2

:launch
rem --- 3) today's log file: log\server_YYYYMMDD.log (rotation is done by server.py) ---
set "LOGF="
for /f "delims=" %%i in ('"%PY%" ops\_start_check.py logpath') do set "LOGF=%%i"
if not defined LOGF set "LOGF=log\server_boot.log"
if not exist log mkdir log
rem cmd redirect goes to log\console.log (only pre-start errors land there);
rem server.py itself writes %LOGF% -- the two must be different files, or Windows locks it
rem record current log length; only echo lines added after start
set "MARK="
for /f %%i in ('"%PY%" ops\_start_check.py mark') do set "MARK=%%i"
if not defined MARK set "MARK=0"

echo Server: http://127.0.0.1:8767/
echo Log   : %LOGF%
rem start the server: -u unbuffered; host 127.0.0.1 = localhost only
rem the server runs in a separate minimized window; closing it stops the service
start "" /min cmd /c ""%PY%" -u server.py --host 127.0.0.1 --port 8767 --log-dir log >> log\console.log 2>&1"

rem --- 3) read back only the lines written after we started ---
rem (ping instead of timeout: timeout fails when stdin is redirected)
rem wait about 5s before reading the log (ping as sleep; timeout fails when stdin redirected)
rem first OpenVINO load may exceed 3s, so 6 pings (about 5s)
ping -n 6 127.0.0.1 >nul
echo.
echo ---------- startup result (new lines in %LOGF%) ----------
"%PY%" ops\_start_check.py banner %MARK%
if errorlevel 1 goto :fail
echo ---------------------------------------------------------------
echo.
echo Next: open http://127.0.0.1:8767/  and verify /api/version , /api/engine
echo.
pause
exit /b 0

:fail
echo.
echo [STOP] server failed to start -- see %LOGF% for the traceback.
echo.
pause
exit /b 1
