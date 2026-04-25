@echo off
cd /d %~dp0
if exist .env (for /f "usebackq tokens=* delims=" %%A in (".env") do set %%A)
python -m mt5_gateway.api_server
