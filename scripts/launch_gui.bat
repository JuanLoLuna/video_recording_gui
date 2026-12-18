@echo off
REM Start the main video recording GUI (conda env video_recording_gui).
REM Double-click to start; the laptop_shortcuts.ps1 script puts a shortcut for this file on the Desktop.
REM Python is looked up in this order (the active conda env is NOT used, it could be the wrong one):
REM   1. %VIDEO_GUI_PYTHON% (full path of python.exe), if you set it
REM   2. %USERPROFILE%\.conda\envs\video_recording_gui\python.exe
REM   3. <root>\envs\video_recording_gui\python.exe for C:\ProgramData\anaconda3, C:\ProgramData\miniconda3,
REM      %USERPROFILE%\anaconda3, %USERPROFILE%\miniconda3, %USERPROFILE%\miniforge3
REM Option --check: print the python path and version, test the imports, open nothing.
REM Any other option is passed on to the program.
setlocal
set "ENVNAME=video_recording_gui"
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
set "PY="
set "NCAND=0"
call :probe "%VIDEO_GUI_PYTHON%"
call :probe "%USERPROFILE%\.conda\envs\%ENVNAME%\python.exe"
call :probe "C:\ProgramData\anaconda3\envs\%ENVNAME%\python.exe"
call :probe "C:\ProgramData\miniconda3\envs\%ENVNAME%\python.exe"
call :probe "%USERPROFILE%\anaconda3\envs\%ENVNAME%\python.exe"
call :probe "%USERPROFILE%\miniconda3\envs\%ENVNAME%\python.exe"
call :probe "%USERPROFILE%\miniforge3\envs\%ENVNAME%\python.exe"
if not defined PY goto :notfound

REM Not activated, so put the env's folders in front of PATH (DLLs are found there).
for %%I in ("%PY%") do set "PREFIX=%%~dpI"
set "PREFIX=%PREFIX:~0,-1%"
set "CONDA_PREFIX=%PREFIX%"
set "PATH=%PREFIX%;%PREFIX%\Library\mingw-w64\bin;%PREFIX%\Library\usr\bin;%PREFIX%\Library\bin;%PREFIX%\Scripts;%PATH%"

if /i "%~1"=="--check" goto :check
cd /d "%ROOT%"
"%PY%" -m gui.main %*
set "RC=%ERRORLEVEL%"
if "%RC%"=="0" exit /b 0
echo.
echo The program ended with an error (exit code %RC%). Read the message above, then press a key to close.
pause
exit /b %RC%

:check
echo Python: %PY%
"%PY%" --version
if errorlevel 1 exit /b 1
"%PY%" -c "import PySide6; print('PySide6', PySide6.__version__)"
if errorlevel 1 goto :checkfail
echo Check OK
exit /b 0
:checkfail
echo Check FAILED: the imports above did not work in this environment.
exit /b 1

:probe
if defined PY exit /b 0
if "%~1"=="" exit /b 0
set /a NCAND+=1
set "CAND%NCAND%=%~1"
if exist "%~1" set "PY=%~1"
exit /b 0

:show
if defined CAND%1 call echo   %%CAND%1%%
exit /b 0

:notfound
echo ERROR: python.exe for the conda environment "%ENVNAME%" was not found.
echo Places looked in:
for /l %%N in (1,1,%NCAND%) do call :show %%N
echo To use another python.exe, set the variable VIDEO_GUI_PYTHON to its full path.
echo.
pause
exit /b 1
