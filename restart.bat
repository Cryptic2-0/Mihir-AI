@echo off
REM ---------------------------------------------------------------------------
REM  Stop and restart the FastAPI backend.
REM
REM    restart.bat          stop the API, start it again
REM    restart.bat stop     stop it and exit
REM    restart.bat reload   start with --reload (restarts itself on a code edit)
REM
REM  The server gets its own window so its log stays readable. The window uses
REM  `cmd /k`, so a crash leaves the traceback on screen instead of vanishing.
REM
REM  The Vite frontend is no longer started here; the API is the whole service
REM  and its docs are browsable at /docs. Run it by hand from .\frontend if it
REM  is ever needed again.
REM ---------------------------------------------------------------------------
setlocal EnableExtensions EnableDelayedExpansion

set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
set "VENV_PY=%ROOT%\venv\Scripts\python.exe"
set "API_PORT=8000"

set "MODE=%~1"
if "%MODE%"=="" set "MODE=start"

if /I not "%MODE%"=="start" if /I not "%MODE%"=="stop" if /I not "%MODE%"=="reload" (
    echo Unknown option "%MODE%". Use: start ^| stop ^| reload
    exit /b 2
)

if not exist "%VENV_PY%" (
    echo ERROR: no virtualenv python at "%VENV_PY%"
    exit /b 1
)

echo.
echo === Stopping ===
call :stop_port %API_PORT% "API"
call :stop_matching python.exe "*uvicorn*app.main*" "API (orphan)"

if /I "%MODE%"=="stop" (
    echo.
    echo API stopped.
    exit /b 0
)

set "RELOAD="
if /I "%MODE%"=="reload" set "RELOAD= --reload"

echo.
echo === Starting ===
echo   API   -^> http://127.0.0.1:%API_PORT%
echo   Docs  -^> http://127.0.0.1:%API_PORT%/docs
start "Image Matcher API" /D "%ROOT%" cmd /k ""%VENV_PY%" -m uvicorn app.main:app --host 127.0.0.1 --port %API_PORT%%RELOAD%"

echo.
echo === Waiting ===
call :wait_for "http://127.0.0.1:%API_PORT%/health" "API"

echo.
echo Open http://127.0.0.1:%API_PORT%/docs to try the two main APIs.
echo Close the API window to stop it, or run: restart.bat stop
exit /b 0


REM --- kill whatever is listening on a port ----------------------------------
:stop_port
set "PORT=%~1"
set "NAME=%~2"
set "HIT="
REM  No `-p tcp` here: that flag is IPv4-only, so a server bound to [::1] would
REM  look like it was never running.
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /I "LISTENING" ^| findstr ":%PORT% "') do (
    if not "%%P"=="0" (
        echo   %NAME%: killing pid %%P on port %PORT%
        REM /T kills the process tree -- a uvicorn parent can leave a child
        REM holding the socket, which then blocks the restart with WinError 10048.
        taskkill /F /T /PID %%P >nul 2>&1
        set "HIT=1"
    )
)
if not defined HIT echo   %NAME%: nothing on port %PORT%
call :wait_port_free %PORT%
exit /b 0


REM --- kill leftovers the port scan missed (dead parent, live child) ---------
REM  Matching on the command line alone is not safe: this very PowerShell call
REM  carries the pattern in its own command line, as do the shells that
REM  launched the server. Pinning the executable name keeps it to the real
REM  server processes, and $PID is excluded so it cannot kill itself.
:stop_matching
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$p = Get-CimInstance Win32_Process | Where-Object { $_.Name -eq '%~1' -and $_.CommandLine -like '%~2' -and $_.ProcessId -ne $PID };" ^
  "foreach ($x in $p) { Write-Host ('   %~3: killing pid ' + $x.ProcessId); Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }"
exit /b 0


REM --- a freed socket is not instant on Windows ------------------------------
:wait_port_free
for /L %%I in (1,1,15) do (
    netstat -ano | findstr /I "LISTENING" | findstr ":%~1 " >nul 2>&1
    if errorlevel 1 exit /b 0
    REM `timeout` refuses to run when stdin is redirected, which is exactly how
    REM this script gets called from another tool. ping is the portable sleep.
    ping -n 2 127.0.0.1 >nul 2>&1
)
echo   WARNING: port %~1 is still bound after 15s
exit /b 0


REM --- poll a URL until it answers ------------------------------------------
:wait_for
for /L %%I in (1,1,60) do (
    curl -s -o nul "%~1" && (
        echo   %~2 is up
        exit /b 0
    )
    ping -n 2 127.0.0.1 >nul 2>&1
)
echo   WARNING: %~2 did not answer at %~1 after 60s -- check its window
exit /b 1
