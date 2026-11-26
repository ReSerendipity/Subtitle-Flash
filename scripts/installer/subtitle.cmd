@echo off
REM ============================================================================
REM  subtitle.cmd - global CLI launcher for the Subtitle-Flash desktop installer
REM ============================================================================
REM  Installed to <InstallDir>\subtitle.cmd and registered on the current
REM  user's PATH by setup.nsi, so `subtitle ...` works from any directory.
REM  Runs the bundled cli.py with the bundled runtime interpreter, NOT the
REM  system Python. Keep this file ASCII-only: .cmd is parsed under the
REM  active code page.
REM
REM  Layout after install:
REM    <InstallDir>\app\runtime\python.exe                 (bundled runtime)
REM    <InstallDir>\app\app\integrated_app\cli.py          (CLI source)
REM    <InstallDir>\app\src\subtitle_flash\                (service layer)
REM    %LOCALAPPDATA%\Subtitle-Flash\models\               (user weights)
REM ============================================================================
setlocal EnableExtensions

set "APPROOT=%~dp0app"
set "PYEXE=%APPROOT%\runtime\python.exe"
set "CLIPY=%APPROOT%\app\integrated_app\cli.py"

if not exist "%PYEXE%" (
    echo [subtitle] ERROR: bundled interpreter not found: %PYEXE% >&2
    echo [subtitle] Reinstall Subtitle-Flash or use the developer CLI. >&2
    exit /b 3
)
if not exist "%CLIPY%" (
    echo [subtitle] ERROR: CLI entry not found: %CLIPY% >&2
    exit /b 3
)

REM --- Offline / local caches: align with app\scripts\desktop_launch.py ---
set "PYTHONNOUSERSITE=1"
set "PYTHONUNBUFFERED=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "HF_HUB_OFFLINE=1"
set "MODELSCOPE_OFFLINE=1"
set "KMP_DUPLICATE_LIB_OK=True"
set "HUGGINGFACE_HUB_CACHE=%APPROOT%\cache\huggingface"
set "MODELSCOPE_CACHE=%APPROOT%\cache\modelscope"
set "TORCH_HOME=%APPROOT%\cache\torch"
set "XDG_CACHE_HOME=%APPROOT%\cache"

REM --- User data / model roots: same values the desktop shell injects ---
if not defined SUBTITLE_FLASH_MODELS_DIR set "SUBTITLE_FLASH_MODELS_DIR=%LOCALAPPDATA%\Subtitle-Flash\models"
if not defined SUBTITLE_FLASH_DATA_DIR set "SUBTITLE_FLASH_DATA_DIR=%LOCALAPPDATA%\Subtitle-Flash\data"
if not defined SUBTITLE_FLASH_LOG_DIR set "SUBTITLE_FLASH_LOG_DIR=%LOCALAPPDATA%\Subtitle-Flash\logs"
if not defined SUBTITLE_FLASH_FFMPEG_DIR set "SUBTITLE_FLASH_FFMPEG_DIR=%APPROOT%\runtime\ffmpeg\bin"
if not defined SUBTITLE_FLASH_FFMPEG set "SUBTITLE_FLASH_FFMPEG=%APPROOT%\runtime\ffmpeg\bin\ffmpeg.exe"

"%PYEXE%" "%CLIPY%" %*
exit /b %ERRORLEVEL%
