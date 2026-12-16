@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"

call Install-StreamedJams.cmd --python-only
if errorlevel 1 goto failed
if exist ".venv\tool-bin\" set "PATH=%CD%\.venv\tool-bin;%PATH%"
".venv\Scripts\python.exe" app.py --open %*
if errorlevel 1 goto failed
popd
exit /b 0

:failed
echo StreamedJams could not start. See the message above.
popd
pause
exit /b 1
