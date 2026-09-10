@echo off
REM ---------------------------------------------------------------------------
REM  Stop and restart the whole project: FastAPI backend + Vite frontend.
REM
REM    restart.bat          stop both, start both, open the browser
REM    restart.bat stop     stop both and exit
REM    restart.bat reload   same as start, but the API restarts on a code edit
REM    restart.bat api      API only, no frontend, no browser
REM
REM  Each server gets its own window so its log stays readable. The windows use
REM  `cmd /k`, so a crash leaves the traceback on screen instead of vanishing.
REM
REM  The browser is opened only after both servers answer, so the first paint is
REM  a working screen rather than a connection error the reviewer has to reload
REM  past.
REM ---------------------------------------------------------------------------
setlocal EnableExtensions EnableDelayedExpansion

set "ROOT=%~dp0"
set "ROOT=%ROOT:~0,-1%"
REM  Two subprojects, calling-panel style. The API must RUN from its own folder:
REM  app\config.py reads .env and writes .\costs.md relative to the working dir.
set "API_DIR=%ROOT%\fastapi-image-analysis"
set "VENV_PY=%API_DIR%\venv\Scripts\python.exe"
REM  Keep the previous Vite app beside the migrated console as a rollback path.
set "WEB_DIR=%ROOT%\react-image-analysis-next"
set "API_PORT=8000"
REM  Pinned in react-image-analysis-next/vite.config.ts with strictPort, so this is the port Vite
REM  uses or it refuses to start. It cannot drift to 5174 behind our back.
set "WEB_PORT=5173"
REM  localhost, not 127.0.0.1: Vite binds whatever `localhost` resolves to, which
REM  on some machines is ::1 only. Polling the IPv4 literal would time out
REM  against a dev server that had been up for a minute.
set "WEB_URL=http://localhost:%WEB_PORT%"

set "MODE=%~1"
if "%MODE%"=="" set "MODE=start"

if /I not "%MODE%"=="start" if /I not "%MODE%"=="stop" if /I not "%MODE%"=="reload" if /I not "%MODE%"=="api" (
    echo Unknown option "%MODE%". Use: start ^| stop ^| reload ^| api
    exit /b 2
)

if not exist "%VENV_PY%" (
    echo ERROR: no virtualenv python at "%VENV_PY%"
    echo        cd fastapi-image-analysis ^&^& python -m venv venv ^&^& venv\Scripts\pip install -r requirements.txt
    exit /b 1
)

set "WANT_WEB=1"
if /I "%MODE%"=="api" set "WANT_WEB="
if /I "%MODE%"=="stop" set "WANT_WEB=1"

echo.
echo === Stopping ===
call :stop_port %API_PORT% "API"
call :stop_matching python.exe "*uvicorn*app.main*" "API (orphan)"
call :stop_port %WEB_PORT% "Web"
call :stop_matching node.exe "*vite*" "Web (orphan)"

if /I "%MODE%"=="stop" (
    echo.
    echo Both stopped.
    exit /b 0
)

REM --- the frontend needs its packages before it can be started --------------
if defined WANT_WEB (
    if not exist "%WEB_DIR%\node_modules" (
        echo.
        echo === Installing frontend packages ===
        echo   node_modules is missing, running npm install in .\react-image-analysis-next
        pushd "%WEB_DIR%"
        call npm install
        set "NPM_RC=!ERRORLEVEL!"
        popd
        if not "!NPM_RC!"=="0" (
            echo   ERROR: npm install failed ^(exit !NPM_RC!^). Is Node installed?
            exit /b 1
        )
    )
)

set "RELOAD="
if /I "%MODE%"=="reload" set "RELOAD= --reload"

echo.
echo === Starting ===
echo   API   -^> http://127.0.0.1:%API_PORT%
echo   Docs  -^> http://127.0.0.1:%API_PORT%/docs
start "Visit Verification API" /D "%API_DIR%" cmd /k ""%VENV_PY%" -m uvicorn app.main:app --host 127.0.0.1 --port %API_PORT%%RELOAD%"

if defined WANT_WEB (
    echo   Web   -^> %WEB_URL%
    start "Visit Verification Web" /D "%WEB_DIR%" cmd /k "npm run dev"
)

echo.
echo === Waiting ===
call :wait_for "http://127.0.0.1:%API_PORT%/health" "API"
set "API_UP=%ERRORLEVEL%"

set "WEB_UP=1"
if defined WANT_WEB (
    call :wait_for "%WEB_URL%/" "Web"
    set "WEB_UP=!ERRORLEVEL!"
)

REM --- only open a browser at something that answered -----------------------
if defined WANT_WEB (
    if "!WEB_UP!"=="0" (
        echo.
        echo === Opening ===
        echo   %WEB_URL%
        start "" "%WEB_URL%"
    ) else (
        echo.
        echo   Not opening a browser: the frontend never answered. Check its window.
    )
) else (
    if "%API_UP%"=="0" (
        echo.
        echo === Opening ===
        echo   http://127.0.0.1:%API_PORT%/docs
        start "" "http://127.0.0.1:%API_PORT%/docs"
    )
)

echo.
if defined WANT_WEB (
    echo Frontend: %WEB_URL%     API docs: http://127.0.0.1:%API_PORT%/docs
) else (
    echo API docs: http://127.0.0.1:%API_PORT%/docs
)
echo Close the server windows to stop them, or run: restart.bat stop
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
        REM /T kills the process tree -- a uvicorn parent, or npm's node child,
        REM can leave a child holding the socket, which then blocks the restart
        REM with WinError 10048.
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
