@echo off
rem Opens Local PC Assistant without a console window.
rem The next line stops Windows from picking up a pythonw.exe placed in the current folder.
set "NoDefaultCurrentDirectoryInExePath=1"
where pythonw >nul 2>nul
if errorlevel 1 goto missing
python -E -s -B -c "import sys, tkinter; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 goto missing
start "" pythonw -E -s -B "%~dp0main.py"
exit /b 0

:missing
echo Local PC Assistant needs Python 3.10 or newer with Tkinter.
echo Install it from python.org, tick "Add python.exe to PATH", then try again.
pause
exit /b 1
