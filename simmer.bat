@echo off
setlocal EnableDelayedExpansion
rem ---------------------------------------------------------------------------
rem simmer - launcher.
rem
rem Finds the newest Houdini install, runs simmer.py under its hython, and
rem forwards every argument. A project keeps its own one-line .bat that calls
rem this one with its own flags.
rem
rem   simmer.bat --hip scene.hip --top /obj/geo1/cache_all
rem
rem Extra flags handled here, not by simmer.py:
rem   -y / --yes    skip the pause at the end, so scripts can chain
rem   --log PATH    also write the console output to PATH
rem ---------------------------------------------------------------------------

set "SKIP_PAUSE=0"
set "LOG_FILE="
set "PY_ARGS="

:parse_args
if "%~1"=="" goto end_parse
if /i "%~1"=="-y"    ( set "SKIP_PAUSE=1" & shift & goto parse_args )
if /i "%~1"=="--yes" ( set "SKIP_PAUSE=1" & shift & goto parse_args )
if /i "%~1"=="--log" ( set "LOG_FILE=%~2" & shift & shift & goto parse_args )
set "PY_ARGS=!PY_ARGS! "%~1""
shift
goto parse_args
:end_parse

set "HYTHON="
for /f "delims=" %%D in ('dir /b /ad /o:-n "C:\Program Files\Side Effects Software\Houdini*" 2^>nul') do (
    if not defined HYTHON (
        if exist "C:\Program Files\Side Effects Software\%%D\bin\hython.exe" (
            set "HYTHON=C:\Program Files\Side Effects Software\%%D\bin\hython.exe"
            set "HOUDINI_VER=%%D"
        )
    )
)
if not defined HYTHON (
    echo ERROR: no Houdini found in "C:\Program Files\Side Effects Software\"
    pause
    exit /b 1
)

set "PY_SCRIPT=%~dp0simmer.py"
if not exist "%PY_SCRIPT%" (
    echo ERROR: simmer.py not found next to this launcher: %PY_SCRIPT%
    pause
    exit /b 1
)

title simmer
echo Houdini: !HOUDINI_VER!
if defined LOG_FILE echo Log    : !LOG_FILE!
echo.

if defined LOG_FILE (
    rem The progress board rewrites its own lines, so a plain redirect fills the
    rem log with cursor escapes. PowerShell's Tee-Object keeps the console live
    rem and the log readable enough to follow with Get-Content -Wait.
    powershell -NoProfile -Command "& '!HYTHON!' '%PY_SCRIPT%' !PY_ARGS! 2>&1 | Tee-Object -FilePath '!LOG_FILE!'"
) else (
    "!HYTHON!" "%PY_SCRIPT%" !PY_ARGS!
)
set "ERR=!ERRORLEVEL!"

echo.
if !ERR! EQU 0 (
    echo   Done.
) else (
    echo   FAILED with exit code !ERR!.
)
if %SKIP_PAUSE% EQU 0 pause
exit /b !ERR!
