@echo off
rem Build VoiceForge.exe (the desktop program's launcher) with MSVC into the VoiceForge folder.
rem Usage: build.cmd [OUT.exe]      (default ..\..\VoiceForge.exe)
rem The toolchain comes from %VCVARS32% if set, else from vswhere, else the VS 18 default path.
rem A 32-bit exe runs on every Windows; it finds 64-bit and 32-bit Pythons alike.
rem The icon is voiceforge\gui\assets\voiceforge.ico (redraw it with: py tools\launcher\make_icon.py).
setlocal
set "HERE=%~dp0"
set "OUT=%~1"
if "%OUT%"=="" set "OUT=%HERE%..\..\VoiceForge.exe"
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if defined VCVARS32 goto havevc
if not exist "%VSWHERE%" goto defaultvc
for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -products * -property installationPath`) do set "VCVARS32=%%i\VC\Auxiliary\Build\vcvars32.bat"
if defined VCVARS32 goto havevc
:defaultvc
set "VCVARS32=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat"
:havevc
set "PATH=%PATH%;%ProgramFiles(x86)%\Microsoft Visual Studio\Installer"
call "%VCVARS32%" >nul 2>&1 || exit /b 1
if not exist "%HERE%obj" mkdir "%HERE%obj"
pushd "%HERE%"
rc /nologo /fo "obj\launcher.res" launcher.rc || (popd & exit /b 1)
cl /nologo /O1 /W4 /WX /MT /DUNICODE /D_UNICODE /Fo"obj\\" /Fe"%OUT%" launcher.c "obj\launcher.res" ^
   /link /SUBSYSTEM:WINDOWS /MANIFEST:NO user32.lib shell32.lib advapi32.lib || (popd & exit /b 1)
popd
echo built %OUT%
