@echo off
rem cc-token-lens launcher for Windows. See lens_cli.py.
where py >nul 2>nul
if %errorlevel%==0 (py -3 "%~dp0cc-token-lens" %*) else (python "%~dp0cc-token-lens" %*)
exit /b %errorlevel%
