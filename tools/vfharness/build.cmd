@echo off
rem Build vfharness.exe (32-bit) with MSVC.  The voice DLLs are 32-bit, so the harness must be x86.
rem Usage: build.cmd [OUTNAME]     (default vfharness; e.g. "build.cmd vfharness_dev")
rem The x86 toolchain comes from %VCVARS32% if set, else from vswhere, else the VS 18 default path.
setlocal
set HERE=%~dp0
set OUT=%~1
if "%OUT%"=="" set OUT=vfharness
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if defined VCVARS32 goto havevc
if not exist "%VSWHERE%" goto defaultvc
for /f "usebackq delims=" %%i in (`"%VSWHERE%" -latest -products * -property installationPath`) do set "VCVARS32=%%i\VC\Auxiliary\Build\vcvars32.bat"
if defined VCVARS32 goto havevc
:defaultvc
set "VCVARS32=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat"
:havevc
call "%VCVARS32%" >nul || exit /b 1
if not exist "%HERE%obj\%OUT%" mkdir "%HERE%obj\%OUT%"
cl /nologo /O2 /W3 /MT /D_CRT_SECURE_NO_WARNINGS /Fo"%HERE%obj\%OUT%\\" /Fe"%HERE%%OUT%.exe" "%HERE%vfharness.c" advapi32.lib || exit /b 1
echo built %HERE%%OUT%.exe
