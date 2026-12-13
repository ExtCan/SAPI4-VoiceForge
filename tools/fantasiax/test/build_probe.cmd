@echo off
rem Build fxprobe.exe (32-bit lifecycle test client for Fantasia X) and wshook_test.exe (how Fantasia X picks
rem the Microsoft reader's phones for the Wave Synth); test-only.
setlocal
set HERE=%~dp0
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if defined VCVARS32 goto havevc
if not exist "%VSWHERE%" goto defaultvc
for /f "delims=" %%i in ('call "%VSWHERE%" -latest -products * -property installationPath') do set "VCVARS32=%%i\VC\Auxiliary\Build\vcvars32.bat"
if defined VCVARS32 goto havevc
:defaultvc
set "VCVARS32=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat"
:havevc
call "%VCVARS32%" >nul || exit /b 1
if not exist "%HERE%obj" mkdir "%HERE%obj"
cl /nologo /EHsc /O2 /W3 /MT /std:c++17 /D_CRT_SECURE_NO_WARNINGS /Fo"%HERE%obj\\" /Fe"%HERE%fxprobe.exe" "%HERE%fxprobe.cpp" ole32.lib user32.lib advapi32.lib uuid.lib || exit /b 1
echo built %HERE%fxprobe.exe
rem wshook_test.exe: how Fantasia X picks the Microsoft reader's phones of each utterance (wshook.cpp)
cl /nologo /EHsc /O2 /W3 /MT /std:c++17 /DWSHOOK_TEST /D_CRT_SECURE_NO_WARNINGS /Fo"%HERE%obj\\" /Fe"%HERE%wshook_test.exe" "%HERE%wshook_test.cpp" "%HERE%..\wshook.cpp" || exit /b 1
echo built %HERE%wshook_test.exe
