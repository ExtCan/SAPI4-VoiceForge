@echo off
call "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat" >nul
cd /d "%~dp0"
cl /nologo /EHsc /O1 /W3 msttsoracle.cpp ole32.lib user32.lib /Fe:msttsoracle.exe
