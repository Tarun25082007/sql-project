@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

REM 1. Check if python is available (avoid Windows Store alias match via where)
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python was not found in your PATH.
    echo Please install Python 3.10+ and ensure it is added to the system PATH.
    echo Download: https://www.python.org/
    pause
    exit /b 1
)

REM 2. Check .env file
if not exist ".env" (
    if exist ".env.example" (
        echo [NOTICE] .env not found. Creating from .env.example...
        copy ".env.example" ".env" >nul
        echo [ACTION REQUIRED] Please update MySQL credentials in .env before continuing.
        start "" notepad ".env"
        pause
    )
)

REM 3. Resolve API_HOST and API_PORT from .env (default 127.0.0.1 / 8000)
set "API_HOST=127.0.0.1"
set "API_PORT=8000"
if exist ".env" (
    for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
        set "ENV_KEY=%%~A"
        set "ENV_VAL=%%~B"
        set "ENV_KEY=!ENV_KEY: =!"
        if defined ENV_VAL (
            set "ENV_VAL=!ENV_VAL:"=!"
            set "ENV_VAL=!ENV_VAL:'=!"
            set "ENV_VAL=!ENV_VAL: =!"
        )
        if /i "!ENV_KEY!"=="API_HOST" if defined ENV_VAL set "API_HOST=!ENV_VAL!"
        if /i "!ENV_KEY!"=="API_PORT" if defined ENV_VAL set "API_PORT=!ENV_VAL!"
    )
)
echo(!API_PORT!| findstr /r "^[0-9][0-9]*$" >nul
if errorlevel 1 set "API_PORT=8000"
set "PROBE_HOST=%API_HOST%"
if "%PROBE_HOST%"=="0.0.0.0" set "PROBE_HOST=127.0.0.1"
set "URL_HOST=%PROBE_HOST%"
if "%PROBE_HOST%"=="::1" set "URL_HOST=[::1]"

REM 4. Check for mysql.connector
python -c "import mysql.connector" >nul 2>&1
if errorlevel 1 (
    echo [INFO] mysql.connector not found. Installing requirements...
    python -m pip install -r backend\requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install requirements.
        pause
        exit /b 1
    )
)

REM 5. Ensure clean showcase databases exist (removes leftover QA tables if present)
python backend\setup_db.py --clean-start
if errorlevel 1 (
    echo.
    echo [ERROR] Database initialization failed. Ensure MySQL 8.0+ is running and .env credentials are valid.
    pause
    exit /b 1
)

REM 6. Wait for API_PORT to bind, then open browser
start "" powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 30;$i++){try{$c=New-Object Net.Sockets.TcpClient('%PROBE_HOST%',%API_PORT%);$c.Close();Start-Process 'http://%URL_HOST%:%API_PORT%';break}catch{Start-Sleep -Milliseconds 300}}"

REM 7. Run the app
python backend\app.py

REM 8. Check error level
if errorlevel 1 (
    echo.
    echo [ERROR] Temporal Engine application exited with an error.
    pause
)

endlocal
exit /b
