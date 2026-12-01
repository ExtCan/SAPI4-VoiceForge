@echo off
call "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat" >nul
cd /d "%~dp0"
cl /nologo /O2 /W3 cart_oracle.c /Fe:build\cart_oracle.exe /Fo:build\ ole32.lib
