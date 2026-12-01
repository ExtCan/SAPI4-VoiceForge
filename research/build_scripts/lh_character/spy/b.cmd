@echo off
cd /d %~dp0
call "C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat" >nul
cl /nologo /O1 /W3 /MT /D_CRT_SECURE_NO_WARNINGS apispy.c
