@echo off
setlocal

cd /d "%~dp0"

REM 1. Check if python is available
where python >nul 2>&1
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

REM 3. Check for mysql.connector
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

REM 4. Wait for port 8000 to bind, then open browser
start "" powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 30;$i++){try{$c=New-Object Net.Sockets.TcpClient('127.0.0.1',8000);$c.Close();Start-Process 'http://127.0.0.1:8000';break}catch{Start-Sleep -Milliseconds 300}}"

REM 5. Run the app
python backend\app.py

REM 6. Check error level
if errorlevel 1 (
    echo.
    echo [ERROR] Temporal Engine application exited with an error.
    pause
)

endlocal
exit /b
