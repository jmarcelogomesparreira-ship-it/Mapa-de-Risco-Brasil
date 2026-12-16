@echo off
chcp 65001 >nul
title Mapa de Risco Brasil - atualizar dados
cd /d "%~dp0"
echo.
echo  ==== Mapa de Risco Brasil: atualizando os dados da CAT ====
echo  (precisa de internet; pode levar de 10 a 30 minutos)
echo.
git pull
python -m pip install --quiet --upgrade pandas requests
python scripts\coletar.py
if errorlevel 1 (
  echo.
  echo  Deu erro na coleta. Tire um print desta tela e mande pro Claude.
  pause
  exit /b 1
)
git add data
git commit -m "dados: atualizacao %date%"
git push
echo.
echo  Pronto! Em 1 ou 2 minutos o site ja mostra os dados novos.
pause
