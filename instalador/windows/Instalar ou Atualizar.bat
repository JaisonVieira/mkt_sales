@echo off
setlocal EnableExtensions
title Agentes - instalar ou atualizar
rem Instala (primeira vez) ou atualiza o sistema de agentes nesta maquina.
rem Mantem sempre: perfis, banco, aprovacoes e chaves (ficam em %USERPROFILE%\agentes-mkt-dados).

set "ORIGEM=%~dp0codigo"
set "DESTINO=%LOCALAPPDATA%\AgentesMkt\codigo"
if not exist "%ORIGEM%\pyproject.toml" (
  echo Nao encontrei a pasta "codigo" ao lado deste arquivo.
  echo Descompacte o .zip inteiro antes ^(botao direito, Extrair tudo^) e rode de novo.
  pause
  exit /b 1
)
echo.
echo  === Sistema de agentes: instalar ou atualizar ===
echo.

set "UV=%USERPROFILE%\.local\bin\uv.exe"
if not exist "%UV%" for /f "delims=" %%u in ('where uv 2^>nul') do set "UV=%%u"
if not exist "%UV%" (
  echo [1/5] Instalando o uv, que cuida do Python...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
  set "UV=%USERPROFILE%\.local\bin\uv.exe"
)
if not exist "%UV%" (
  echo Nao consegui instalar o uv. Verifique a internet e rode de novo.
  pause
  exit /b 1
)
echo [1/5] uv pronto.

echo [2/5] Fechando o sistema, se estiver aberto...
if exist "%DESTINO%\pyproject.toml" (
  pushd "%DESTINO%"
  "%UV%" run --no-sync python -m agentes_mkt desligar >nul 2>nul
  popd
)

echo [3/5] Copiando o programa para %DESTINO% ...
robocopy "%ORIGEM%" "%DESTINO%" /MIR /XD .venv /XF .instalacao /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (
  echo Nao consegui copiar os arquivos. Feche o sistema ^(tela Sistema, Desligar^) e rode de novo.
  pause
  exit /b 1
)

echo [4/5] Preparando o Python e as dependencias ^(na primeira vez leva alguns minutos^)...
pushd "%DESTINO%"
"%UV%" sync --no-dev
if errorlevel 1 (
  echo Nao consegui preparar as dependencias. Verifique a internet e rode de novo.
  popd
  pause
  exit /b 1
)

".venv\Scripts\python.exe" -c "pass" >nul 2>nul
if errorlevel 1 (
  echo.
  echo O Windows bloqueou o Python baixado ^(Controle Inteligente de Aplicativos^).
  echo Instale o Python 3.13 oficial com o comando abaixo ^(ou pelo site python.org^),
  echo apague a pasta "%DESTINO%\.venv" e rode este instalador de novo:
  echo.
  echo     winget install -e --id Python.Python.3.13
  echo.
  popd
  pause
  exit /b 1
)

echo [5/5] Pasta de dados, perfis e atalho...
"%UV%" run --no-sync python -m agentes_mkt instalar
for %%f in ("%~dp0perfis\*.md") do "%UV%" run --no-sync python -m agentes_mkt instalar --copiar "%%~ff"
"%UV%" run --no-sync python -m agentes_mkt atalho
echo.
"%UV%" run --no-sync python -m agentes_mkt check
popd

echo.
echo Pronto! Abrindo o sistema. Da proxima vez, use o atalho "Agentes" na Area de Trabalho.
start "" wscript.exe "%DESTINO%\instalador\windows\Abrir Agentes.vbs"
timeout /t 15
