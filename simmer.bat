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
rem Extra flag handled here, not by simmer.py:
rem   -y / --yes    skip the pause at the end, so scripts can chain
rem simmer.py draws a full-screen view and sends the Houdini output to --log.
rem ---------------------------------------------------------------------------

rem Read the launcher's own folder now: every shift below also moves %0.
set "SIMMER_DIR=%~dp0"
set "PY_SCRIPT=%~dp0simmer.py"
set "SKIP_PAUSE=0"
set "LOG_FILE="
set "PY_ARGS="

:parse_args
if "%~1"=="" goto end_parse
if /i "%~1"=="-y"    ( set "SKIP_PAUSE=1" & shift & goto parse_args )
if /i "%~1"=="--yes" ( set "SKIP_PAUSE=1" & shift & goto parse_args )
if /i "%~1"=="--log" set "LOG_FILE=%~2"
if /i "%~1"=="--hip" set "HIP_ARG=%~2"
set "PY_ARGS=!PY_ARGS! "%~1""
shift
goto parse_args
:end_parse

rem Prefer the Houdini that saved the scene: a newer one opens it with other
rem node versions and without plug-ins (Axiom) built for the older one. A
rem directory for --hip means its newest .hip, as simmer.py reads it.
set "HYTHON="
set "HIP_VER="
if defined HIP_ARG (
    for /f "usebackq delims=" %%V in (`powershell -NoProfile -ExecutionPolicy Bypass -File "!SIMMER_DIR!hip_version.ps1" "!HIP_ARG!"`) do set "HIP_VER=%%V"
)
if defined HIP_VER if exist "C:\Program Files\Side Effects Software\Houdini !HIP_VER!\bin\hython.exe" (
    set "HYTHON=C:\Program Files\Side Effects Software\Houdini !HIP_VER!\bin\hython.exe"
    set "HOUDINI_VER=Houdini !HIP_VER! (saved the scene)"
)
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
    if %SKIP_PAUSE% EQU 0 pause
    exit /b 1
)

if not exist "%PY_SCRIPT%" (
    echo ERROR: simmer.py not found next to this launcher: %PY_SCRIPT%
    if %SKIP_PAUSE% EQU 0 pause
    exit /b 1
)

title simmer
echo Houdini: !HOUDINI_VER!
if defined LOG_FILE echo Log    : !LOG_FILE!
echo.

"!HYTHON!" "%PY_SCRIPT%" !PY_ARGS!
set "ERR=!ERRORLEVEL!"

echo.
if !ERR! EQU 0 (
    echo   Done.
) else (
    echo   FAILED with exit code !ERR!.
)
if %SKIP_PAUSE% EQU 0 pause
exit /b !ERR!
