' Abre o sistema de agentes com dois cliques, sem janela preta.
' Se ja estiver aberto, so abre o navegador. Registro em <pasta de dados>\data\logs\sistema.log
' Se nada abrir, use "Abrir Agentes (com janela).bat" para ver a mensagem de erro.
Option Explicit
Dim fso, sh, pasta, uv
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
pasta = fso.GetParentFolderName(fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName)))
sh.CurrentDirectory = pasta
uv = sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\.local\bin\uv.exe"
If Not fso.FileExists(uv) Then uv = "uv"
sh.Run """" & uv & """ run python -m agentes_mkt abrir", 0, False
