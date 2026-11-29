@echo off
rem Windows shim: runs the Docker-based Flagsmith CLI wrapper through Git Bash.
"%ProgramFiles%\Git\bin\bash.exe" "%~dp0flagsmith" %*
