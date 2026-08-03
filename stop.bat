@echo off
cd /d %~dp0
title 宸盈持仓助手-关闭器
echo ==========================================
echo    宸盈·持仓助手 关闭器
echo ==========================================
echo.

REM 查找5000端口监听进程并结束
set PID=
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":5000" ^| findstr "LISTENING"') do set PID=%%a

if defined PID (
  echo 正在关闭服务 [PID: %PID%]...
  taskkill /f /pid %PID% >nul 2>&1
  echo.
  echo ==========================================
  echo   服务已关闭
  echo ==========================================
) else (
  echo.
  echo ==========================================
  echo   服务未在运行
  echo ==========================================
)

%SystemRoot%\System32\timeout.exe /t 3 /nobreak >nul
exit
