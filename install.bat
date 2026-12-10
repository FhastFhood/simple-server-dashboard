@echo off
rem Windows: double-click this. It opens the installer in your browser.
cd /d "%~dp0"
where py >nul 2>nul && (py -3 install.py %* & goto :eof)
where python >nul 2>nul && (python install.py %* & goto :eof)
echo Python 3 was not found.
echo Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH"),
echo then run this file again.
pause
