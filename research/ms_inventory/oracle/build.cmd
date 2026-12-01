@echo off
rem Builds the 32-bit oracle harness (needs MSVC x86 toolset).
call "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat" >nul
cd /d "%~dp0"
cl /nologo /O2 /W3 /MT inv_oracle.c /Fe:inv_oracle.exe /link /DYNAMICBASE:NO
