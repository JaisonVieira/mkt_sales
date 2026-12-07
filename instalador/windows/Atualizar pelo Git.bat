@echo off
rem Para a maquina do Jaison (com Git): baixa a versao nova do GitHub e atualiza as dependencias.
cd /d "%~dp0..\.."
set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not exist "%UV%" set "UV=uv"
"%UV%" run --no-sync agentes desligar
git pull --ff-only || (echo Nao consegui atualizar pelo Git. & pause & exit /b 1)
"%UV%" sync
"%UV%" run agentes check
"%UV%" run --no-sync agentes atalho
echo.
echo Atualizado. Abra pelo atalho "Agentes".
pause
