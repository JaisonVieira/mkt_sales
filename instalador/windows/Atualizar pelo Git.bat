@echo off
setlocal EnableExtensions
rem Para a maquina do Jaison (com Git): baixa a versao nova do GitHub e atualiza as dependencias.
cd /d "%~dp0..\.."
set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not exist "%UV%" set "UV=uv"
rem O Controle Inteligente de Aplicativos do Windows bloqueia o Python baixado pelo uv (os error 4551).
rem Por isso o ambiente usa SO o Python oficial instalado (python.org), que e assinado.
set "UV_PYTHON_PREFERENCE=only-system"

"%UV%" run --no-sync python -m agentes_mkt desligar >nul 2>nul
git pull --ff-only || (echo Nao consegui atualizar pelo Git. & pause & exit /b 1)

"%UV%" python find 3.13 >nul 2>nul
if errorlevel 1 (
  echo.
  echo Falta o Python 3.13 oficial neste computador. Instale com o comando abaixo
  echo ^(ou pelo site python.org, marcando "Add python.exe to PATH"^) e rode este arquivo de novo:
  echo.
  echo     winget install -e --id Python.Python.3.13
  echo.
  pause
  exit /b 1
)

rem Ambiente criado com o Python baixado pelo uv, ou bloqueado pelo Windows: recria com o oficial.
set "RECRIAR="
if exist ".venv\pyvenv.cfg" findstr /i /l /c:"\\uv\\python\\" ".venv\pyvenv.cfg" >nul && set "RECRIAR=1"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "pass" >nul 2>nul || set "RECRIAR=1"
)
if defined RECRIAR (
  echo Recriando o ambiente Python com o Python oficial...
  rmdir /s /q ".venv"
)

"%UV%" sync || (echo Nao consegui preparar as dependencias. & pause & exit /b 1)
".venv\Scripts\python.exe" -c "pass" >nul 2>nul
if errorlevel 1 (
  echo.
  echo O Windows ainda bloqueia o Python do ambiente ^(.venv^). Mande um print desta tela para o suporte.
  pause
  exit /b 1
)
"%UV%" run python -m agentes_mkt check
"%UV%" run --no-sync python -m agentes_mkt atalho
echo.
echo Atualizado. Abra pelo atalho "Agentes".
pause
