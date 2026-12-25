@echo off
call "%~dp0live-translate.cmd" --translator google %*
exit /b %ERRORLEVEL%
