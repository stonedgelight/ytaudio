@echo off
rem Instala ou atualiza o ytaudio no Windows (duplo clique). Aceita as opcoes do install.ps1.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
