@echo off
rem Abre o sistema mostrando as mensagens (para descobrir por que nao abriu).
cd /d "%~dp0..\.."
set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not exist "%UV%" set "UV=uv"
"%UV%" run python -m agentes_mkt abrir
pause
