@echo off
echo AWS Backup Tool Startup Script
echo ==============================

REM Check if config file exists
if not exist config.py (
    echo.
    echo WARNING: config.py file not found!
    echo Please copy config.py.example to config.py and configure your AWS credentials.
    echo.
    echo You can also use AWS CLI configuration instead:
    echo aws configure
    echo.
    pause
)

REM Check if virtual environment exists
if not exist venv (
    echo Creating virtual environment...
    python -m venv venv
)

REM Activate virtual environment
echo Activating virtual environment...
call venv\Scripts\activate

REM Check if required libraries are installed
pip show boto3 >nul 2>&1
if %errorlevel% neq 0 (
    echo Installing boto3...
    pip install boto3
)

REM Start backup tool
echo Starting backup tool...
python backup_gui_with_explorer.py

REM Deactivate virtual environment
call deactivate

echo.
echo Backup tool has been terminated.
pause 