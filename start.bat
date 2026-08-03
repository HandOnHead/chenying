@echo off
chcp 65001 >nul
cd /d %~dp0
echo ============================================
echo   股票建仓记录可视化页面
echo   本机访问:   http://127.0.0.1:5000
echo   局域网访问: http://本机IP:5000
echo   关闭本窗口即停止服务
echo ============================================
python app.py
pause
