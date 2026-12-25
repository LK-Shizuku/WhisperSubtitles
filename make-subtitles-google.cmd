@echo off
call "%~dp0make-subtitles.cmd" %* --translator google
exit /b %ERRORLEVEL%
