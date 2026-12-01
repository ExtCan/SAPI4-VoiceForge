@echo off
rem Build sapi4render.exe (32-bit) with MSVC.
rem Usage: build.cmd [OUTNAME]     (default sapi4render; e.g. "build.cmd sapi4render_dev" builds
rem                                 sapi4render_dev.exe and leaves a running sapi4render.exe alone)
rem The x86 toolchain comes from %VCVARS32% if set, else from vswhere, else the VS 18 default path.
setlocal
set HERE=%~dp0
set OUT=%~1
if "%OUT%"=="" set OUT=sapi4render
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if defined VCVARS32 goto havevc
if not exist "%VSWHERE%" goto defaultvc
for /f "delims=" %%i in ('call "%VSWHERE%" -latest -products * -property installationPath') do set "VCVARS32=%%i\VC\Auxiliary\Build\vcvars32.bat"
if defined VCVARS32 goto havevc
:defaultvc
set "VCVARS32=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat"
:havevc
call "%VCVARS32%" >nul || exit /b 1
if not exist "%HERE%obj\%OUT%" mkdir "%HERE%obj\%OUT%"
cl /nologo /EHsc /O2 /W3 /MT /std:c++17 /D_CRT_SECURE_NO_WARNINGS /Fo"%HERE%obj\%OUT%\\" /Fe"%HERE%%OUT%.exe" "%HERE%sapi4render.cpp" ole32.lib user32.lib advapi32.lib || exit /b 1
echo built %HERE%%OUT%.exe
