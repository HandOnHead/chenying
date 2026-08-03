@echo off
cd /d %~dp0
title 宸盈持仓助手-启动器
echo ==========================================
echo    宸盈·持仓助手 启动器
echo ==========================================
echo.

REM 检查服务是否已在运行(5000端口)
netstat -ano | findstr ":5000" | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 goto running

echo 正在启动服务...
start "" pythonw app.py

REM 等待端口就绪(最多15秒)
set /a n=0
:wait
netstat -ano | findstr ":5000" | findstr "LISTENING" >nul 2>&1
if %errorlevel%==0 goto ok
set /a n+=1
if %n% geq 15 goto fail
%SystemRoot%\System32\timeout.exe /t 1 /nobreak >nul
goto wait

:ok
echo.
echo ==========================================
echo   启动成功!
echo ==========================================
%SystemRoot%\System32\timeout.exe /t 1 /nobreak >nul
start http://127.0.0.1:5000
echo 已自动打开浏览器。
echo.
echo 本窗口可随时关闭,服务在后台运行。
echo 关闭服务请运行 stop.bat
%SystemRoot%\System32\timeout.exe /t 5 /nobreak >nul
exit

:running
echo 服务已在运行,直接打开浏览器...
start http://127.0.0.1:5000
%SystemRoot%\System32\timeout.exe /t 3 /nobreak >nul
exit

:fail
echo.
echo   启动失败:请检查 Python 环境或端口占用
echo.
pause
