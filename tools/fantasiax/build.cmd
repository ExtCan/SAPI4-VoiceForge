@echo off
rem Build FantasiaX.dll (32-bit SAPI 4 engine) with MSVC.
rem Usage: build.cmd [OUTNAME]   (default FantasiaX; e.g. "build.cmd FantasiaX_dev" builds FantasiaX_dev.dll
rem                               and leaves a FantasiaX.dll that a running program has loaded alone)
rem The effect library tools\fantasiax\fxdsp (fxdsp.c + fxdsp.h) is compiled in when it is present
rem (FX_HAVE_FXDSP), with the Wave Synth (fxdsp\ws_*.c, and wshook.cpp, which hears the Microsoft
rem reader's phones); without it, or if that build fails, only the built-in test effects exist
rem (a warning says so). The x86 toolchain comes from %VCVARS32% if set, else from vswhere, else the
rem VS 18 default path.
setlocal
set HERE=%~dp0
set OUT=%~1
if "%OUT%"=="" set OUT=FantasiaX
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if defined VCVARS32 goto havevc
if not exist "%VSWHERE%" goto defaultvc
for /f "delims=" %%i in ('call "%VSWHERE%" -latest -products * -property installationPath') do set "VCVARS32=%%i\VC\Auxiliary\Build\vcvars32.bat"
if defined VCVARS32 goto havevc
:defaultvc
set "VCVARS32=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars32.bat"
:havevc
call "%VCVARS32%" >nul || exit /b 1
set OBJ=%HERE%obj\%OUT%
if not exist "%OBJ%" mkdir "%OBJ%"
rc /nologo /fo"%OBJ%\FantasiaX.res" "%HERE%FantasiaX.rc" || exit /b 1
if not exist "%HERE%fxdsp\fxdsp.h" goto plain
if not exist "%HERE%fxdsp\*.c" goto plain
echo using the fxdsp effect library
rem every fxdsp\*.c, with the library's own flags (/fp:precise keeps the parity with voiceforge.fx)
if exist "%OBJ%\fxdsp" rmdir /s /q "%OBJ%\fxdsp"
mkdir "%OBJ%\fxdsp"
cl /nologo /c /O2 /W3 /MT /fp:precise /DNDEBUG /D_CRT_SECURE_NO_WARNINGS /I"%HERE%fxdsp" /Fo"%OBJ%\fxdsp\\" "%HERE%fxdsp\*.c" || goto fxfail
cl /nologo /LD /EHsc /O2 /W3 /MT /std:c++17 /DNDEBUG /D_CRT_SECURE_NO_WARNINGS /DFX_HAVE_FXDSP /Fo"%OBJ%\\" /Fe"%HERE%%OUT%.dll" ^
   "%HERE%FantasiaX.cpp" "%HERE%fxchain.cpp" "%HERE%wshook.cpp" "%OBJ%\fxdsp\*.obj" "%OBJ%\FantasiaX.res" ^
   /link /DEF:"%HERE%FantasiaX.def" /IMPLIB:"%OBJ%\%OUT%.lib" ole32.lib advapi32.lib user32.lib uuid.lib && goto done
:fxfail
echo WARNING: building with fxdsp failed; building FantasiaX without it (only the built-in test effects run)
:plain
cl /nologo /LD /EHsc /O2 /W3 /MT /std:c++17 /DNDEBUG /D_CRT_SECURE_NO_WARNINGS /Fo"%OBJ%\\" /Fe"%HERE%%OUT%.dll" ^
   "%HERE%FantasiaX.cpp" "%HERE%fxchain.cpp" "%OBJ%\FantasiaX.res" ^
   /link /DEF:"%HERE%FantasiaX.def" /IMPLIB:"%OBJ%\%OUT%.lib" ole32.lib advapi32.lib user32.lib uuid.lib || exit /b 1
:done
echo built %HERE%%OUT%.dll
exit /b 0
