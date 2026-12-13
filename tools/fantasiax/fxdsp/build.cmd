@echo off
rem Build the fxdsp effect library and the Wave Synth (ws_*.c).
rem   build.cmd              64-bit test DLL fxdsp64.dll (loaded by voiceforge.fx.native and the tests)
rem   build.cmd NAME         64-bit DLL NAME.dll (a dev name, to leave a loaded fxdsp64.dll alone)
rem   build.cmd check32      compile all sources for x86 (what FantasiaX.dll links) into obj\x86\fxdsp32.lib
rem The toolchains come from %VCVARS64% / %VCVARS32% if set, else vswhere, else the VS 18 default path.
rem Always /fp:precise: the parity with the numpy reference relies on unfused IEEE double arithmetic.
setlocal
set HERE=%~dp0
set SRC="%HERE%fx_core.c" "%HERE%fx_pitch.c" "%HERE%fx_stages.c" "%HERE%fx_chain.c" "%HERE%fx_emo_dsp.c" "%HERE%fx_emo_style.c" "%HERE%ws_rng.c" "%HERE%ws_np.c" "%HERE%ws_score.c" "%HERE%ws_engine.c" "%HERE%ws_api.c"
set VSROOT=
if exist "%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" call :vswhere
if "%VSROOT%"=="" set "VSROOT=C:\Program Files\Microsoft Visual Studio\18\Community"
if /i "%~1"=="check32" goto check32

set OUT=%~1
if "%OUT%"=="" set OUT=fxdsp64
if not defined VCVARS64 set "VCVARS64=%VSROOT%\VC\Auxiliary\Build\vcvars64.bat"
call "%VCVARS64%" >nul || exit /b 1
if not exist "%HERE%obj\%OUT%" mkdir "%HERE%obj\%OUT%"
cl /nologo /O2 /W3 /MD /fp:precise /LD /DFXDSP_BUILD_DLL /D_CRT_SECURE_NO_WARNINGS /Fo"%HERE%obj\%OUT%\\" /Fe"%HERE%%OUT%.dll" %SRC% /link /IMPLIB:"%HERE%obj\%OUT%\%OUT%.lib" || exit /b 1
echo built %HERE%%OUT%.dll
exit /b 0

:check32
if not defined VCVARS32 set "VCVARS32=%VSROOT%\VC\Auxiliary\Build\vcvars32.bat"
call "%VCVARS32%" >nul || exit /b 1
if not exist "%HERE%obj\x86" mkdir "%HERE%obj\x86"
cl /nologo /c /O2 /W3 /MT /fp:precise /D_CRT_SECURE_NO_WARNINGS /Fo"%HERE%obj\x86\\" %SRC% || exit /b 1
lib /nologo /out:"%HERE%obj\x86\fxdsp32.lib" "%HERE%obj\x86\fx_core.obj" "%HERE%obj\x86\fx_pitch.obj" "%HERE%obj\x86\fx_stages.obj" "%HERE%obj\x86\fx_chain.obj" "%HERE%obj\x86\fx_emo_dsp.obj" "%HERE%obj\x86\fx_emo_style.obj" "%HERE%obj\x86\ws_rng.obj" "%HERE%obj\x86\ws_np.obj" "%HERE%obj\x86\ws_score.obj" "%HERE%obj\x86\ws_engine.obj" "%HERE%obj\x86\ws_api.obj" || exit /b 1
echo built %HERE%obj\x86\fxdsp32.lib (x86 compile check)
exit /b 0

:vswhere
pushd "%ProgramFiles(x86)%\Microsoft Visual Studio\Installer"
for /f "usebackq delims=" %%i in (`vswhere.exe -latest -products * -property installationPath`) do set "VSROOT=%%i"
popd
exit /b 0
