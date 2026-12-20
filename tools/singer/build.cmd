@echo off
rem Build the VoiceForge Singer VST3 instrument (64-bit, for FL Studio and other VST3 hosts) with MSVC.
rem
rem Usage: build.cmd [clean]
rem   Makes the plugin bundle "VoiceForge Singer.vst3" in this folder (FL Studio loads the folder; the DLL is
rem   Contents\x86_64-win\VoiceForge Singer.vst3 inside it) and, in obj\, the test programs schedule_test.exe
rem   and hosttest.exe and Steinberg's plugin checker validator.exe. The SDK parts are compiled once into
rem   obj\sdk; "clean" deletes obj\ first.
rem
rem Needs Steinberg's VST3 SDK (MIT licence; https://github.com/steinbergmedia/vst3sdk, tag v3.8.1_build_84):
rem set VST3_SDK to the folder that holds its base, pluginterfaces and public.sdk folders, or put that folder
rem here as vst3sdk. The x64 toolchain comes from %VCVARS64% if set, else from vswhere, else the VS 18 default
rem path. install.cmd copies the built bundle into the VST3 folder.
setlocal EnableExtensions
set "HERE=%~dp0"
if defined VST3_SDK goto havesdk
if exist "%HERE%vst3sdk\pluginterfaces\base\funknown.h" set "VST3_SDK=%HERE%vst3sdk"
if defined VST3_SDK goto havesdk
echo VST3_SDK is not set: set it to the VST3 SDK folder (see the top of build.cmd)
exit /b 1
:havesdk
if exist "%VST3_SDK%\pluginterfaces\base\funknown.h" goto sdkok
echo "%VST3_SDK%" is not the VST3 SDK folder (it has no pluginterfaces\base\funknown.h)
exit /b 1
:sdkok
set "VSWHERE=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
if defined VCVARS64 goto havevc
if not exist "%VSWHERE%" goto defaultvc
for /f "delims=" %%i in ('call "%VSWHERE%" -latest -products * -property installationPath') do set "VCVARS64=%%i\VC\Auxiliary\Build\vcvars64.bat"
if defined VCVARS64 goto havevc
:defaultvc
set "VCVARS64=C:\Program Files\Microsoft Visual Studio\18\Community\VC\Auxiliary\Build\vcvars64.bat"
:havevc
rem (vcvars64 runs vswhere.exe itself and says it is missing when that is not on PATH)
if exist "%VSWHERE%" set "PATH=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer;%PATH%"
call "%VCVARS64%" >nul || exit /b 1

set "OBJ=%HERE%obj"
if /i "%~1"=="clean" if exist "%OBJ%" rmdir /s /q "%OBJ%"
if not exist "%OBJ%" mkdir "%OBJ%"
set "S=%VST3_SDK%"
rem the SDK's own MSVC settings (its cmake\modules\SMTG_PlatformToolset.cmake), without /fp:fast
set CF=/nologo /c /std:c++17 /EHsc /MT /O2 /W3 /Zc:__cplusplus /DRELEASE=1 /D_UNICODE /D_CRT_SECURE_NO_WARNINGS /MP /I"%VST3_SDK%"

rem ---- the SDK: base, pluginterfaces, the plugin classes (obj\sdk\vst3sdk.lib)
if exist "%OBJ%\sdk\vst3sdk.lib" goto sdkdone
echo compiling the VST3 SDK
if not exist "%OBJ%\sdk" mkdir "%OBJ%\sdk"
cl %CF% /Fo"%OBJ%\sdk\\" ^
  "%S%\base\source\baseiids.cpp" "%S%\base\source\fbuffer.cpp" "%S%\base\source\fdebug.cpp" ^
  "%S%\base\source\fdynlib.cpp" "%S%\base\source\fobject.cpp" "%S%\base\source\fstreamer.cpp" ^
  "%S%\base\source\fstring.cpp" "%S%\base\source\timer.cpp" "%S%\base\source\updatehandler.cpp" ^
  "%S%\base\thread\source\fcondition.cpp" "%S%\base\thread\source\flock.cpp" ^
  "%S%\pluginterfaces\base\conststringtable.cpp" "%S%\pluginterfaces\base\coreiids.cpp" ^
  "%S%\pluginterfaces\base\funknown.cpp" "%S%\pluginterfaces\base\ustring.cpp" ^
  "%S%\public.sdk\source\common\commoniids.cpp" "%S%\public.sdk\source\common\commonstringconvert.cpp" ^
  "%S%\public.sdk\source\common\openurl.cpp" "%S%\public.sdk\source\common\systemclipboard_win32.cpp" ^
  "%S%\public.sdk\source\common\threadchecker_win32.cpp" "%S%\public.sdk\source\common\readfile.cpp" ^
  "%S%\public.sdk\source\common\pluginview.cpp" "%S%\public.sdk\source\common\memorystream.cpp" ^
  "%S%\public.sdk\source\main\pluginfactory.cpp" ^
  "%S%\public.sdk\source\vst\vstaudioeffect.cpp" "%S%\public.sdk\source\vst\vstbus.cpp" ^
  "%S%\public.sdk\source\vst\vstcomponent.cpp" "%S%\public.sdk\source\vst\vstcomponentbase.cpp" ^
  "%S%\public.sdk\source\vst\vstinitiids.cpp" ^
  "%S%\public.sdk\source\vst\vstnoteexpressiontypes.cpp" "%S%\public.sdk\source\vst\vstparameters.cpp" ^
  "%S%\public.sdk\source\vst\vstrepresentation.cpp" "%S%\public.sdk\source\vst\vstsinglecomponenteffect.cpp" ^
  "%S%\public.sdk\source\vst\vstpresetfile.cpp" ^
  "%S%\public.sdk\source\vst\utility\stringconvert.cpp" "%S%\public.sdk\source\vst\utility\systemtime.cpp" ^
  || exit /b 1
lib /nologo /out:"%OBJ%\sdk\vst3sdk.lib" "%OBJ%\sdk\*.obj" || exit /b 1
:sdkdone

rem ---- the SDK's hosting classes (the test host and the validator: obj\hosting\vst3hosting.lib)
if exist "%OBJ%\hosting\vst3hosting.lib" goto hostingdone
echo compiling the VST3 SDK's hosting classes
if not exist "%OBJ%\hosting" mkdir "%OBJ%\hosting"
cl %CF% /Fo"%OBJ%\hosting\\" ^
  "%S%\public.sdk\source\vst\hosting\connectionproxy.cpp" "%S%\public.sdk\source\vst\hosting\eventlist.cpp" ^
  "%S%\public.sdk\source\vst\hosting\hostclasses.cpp" "%S%\public.sdk\source\vst\hosting\module.cpp" ^
  "%S%\public.sdk\source\vst\hosting\parameterchanges.cpp" "%S%\public.sdk\source\vst\hosting\pluginterfacesupport.cpp" ^
  "%S%\public.sdk\source\vst\hosting\processdata.cpp" "%S%\public.sdk\source\vst\hosting\module_win32.cpp" ^
  "%S%\public.sdk\source\vst\hosting\plugprovider.cpp" ^
  || exit /b 1
lib /nologo /out:"%OBJ%\hosting\vst3hosting.lib" "%OBJ%\hosting\*.obj" || exit /b 1
:hostingdone

rem ---- the plugin
set "BUNDLE=%HERE%VoiceForge Singer.vst3"
set "DLLDIR=%BUNDLE%\Contents\x86_64-win"
if not exist "%DLLDIR%" mkdir "%DLLDIR%"
if not exist "%BUNDLE%\Contents\Resources" mkdir "%BUNDLE%\Contents\Resources"
if not exist "%OBJ%\plugin" mkdir "%OBJ%\plugin"
rc /nologo /fo"%OBJ%\plugin\singer.res" "%HERE%singer.rc" || exit /b 1
cl %CF% /DNOMINMAX /DUNICODE /Fo"%OBJ%\plugin\\" ^
  "%HERE%plugin.cpp" "%HERE%view.cpp" "%HERE%link.cpp" "%HERE%pyfind.cpp" "%HERE%schedule.cpp" ^
  "%HERE%settings.cpp" "%HERE%factory.cpp" ^
  "%S%\public.sdk\source\main\dllmain.cpp" "%S%\public.sdk\source\main\moduleinit.cpp" ^
  || exit /b 1
link /nologo /DLL /OUT:"%DLLDIR%\VoiceForge Singer.vst3" /IMPLIB:"%OBJ%\plugin\singer.lib" /PDB:"%OBJ%\plugin\singer.pdb" ^
  "%OBJ%\plugin\*.obj" "%OBJ%\plugin\singer.res" "%OBJ%\sdk\vst3sdk.lib" ^
  user32.lib gdi32.lib comctl32.lib comdlg32.lib shell32.lib ole32.lib advapi32.lib uuid.lib || exit /b 1
copy /y "%HERE%LICENSE-VST3-SDK.md" "%BUNDLE%\Contents\Resources\" >nul
echo built %DLLDIR%\VoiceForge Singer.vst3

rem ---- the tests
if not exist "%OBJ%\test" mkdir "%OBJ%\test"
cl /nologo /std:c++17 /EHsc /MT /O2 /W3 /DNOMINMAX /D_CRT_SECURE_NO_WARNINGS /Fo"%OBJ%\test\\" /Fe"%OBJ%\schedule_test.exe" ^
  "%HERE%test\schedule_test.cpp" "%HERE%schedule.cpp" || exit /b 1
if not exist "%HERE%test\hosttest.cpp" goto nohosttest
cl %CF% /DNOMINMAX /DUNICODE /Fo"%OBJ%\test\\" "%HERE%test\hosttest.cpp" || exit /b 1
link /nologo /OUT:"%OBJ%\hosttest.exe" "%OBJ%\test\hosttest.obj" "%OBJ%\hosting\vst3hosting.lib" "%OBJ%\sdk\vst3sdk.lib" gdi32.lib ^
  user32.lib ole32.lib shell32.lib advapi32.lib uuid.lib || exit /b 1
:nohosttest

rem ---- Steinberg's validator (public.sdk\samples\vst-hosting\validator)
if exist "%OBJ%\validator.exe" goto done
echo compiling the VST3 validator
if not exist "%OBJ%\validator" mkdir "%OBJ%\validator"
set "T=%S%\public.sdk\source\vst\testsuite"
cl %CF% /Fo"%OBJ%\validator\\" ^
  "%S%\public.sdk\samples\vst-hosting\validator\source\main.cpp" ^
  "%S%\public.sdk\samples\vst-hosting\validator\source\usediids.cpp" ^
  "%S%\public.sdk\samples\vst-hosting\validator\source\validator.cpp" ^
  "%S%\public.sdk\source\main\moduleinit.cpp" "%S%\public.sdk\source\vst\moduleinfo\moduleinfoparser.cpp" ^
  "%S%\public.sdk\source\vst\hosting\test\connectionproxytest.cpp" "%S%\public.sdk\source\vst\hosting\test\eventlisttest.cpp" ^
  "%S%\public.sdk\source\vst\hosting\test\hostclassestest.cpp" "%S%\public.sdk\source\vst\hosting\test\miditovsttest.cpp" ^
  "%S%\public.sdk\source\vst\hosting\test\parameterchangestest.cpp" ^
  "%S%\public.sdk\source\vst\hosting\test\pluginterfacesupporttest.cpp" ^
  "%S%\public.sdk\source\vst\hosting\test\processdatatest.cpp" ^
  "%T%\bus\busactivation.cpp" "%T%\bus\busconsistency.cpp" "%T%\bus\businvalidindex.cpp" ^
  "%T%\bus\checkaudiobusarrangement.cpp" "%T%\bus\scanbusses.cpp" "%T%\bus\sidechainarrangement.cpp" ^
  "%T%\general\editorclasses.cpp" "%T%\general\midilearn.cpp" "%T%\general\midimapping.cpp" ^
  "%T%\general\plugcompat.cpp" "%T%\general\scanparameters.cpp" "%T%\general\suspendresume.cpp" ^
  "%T%\general\terminit.cpp" "%T%\noteexpression\keyswitch.cpp" "%T%\noteexpression\noteexpression.cpp" ^
  "%T%\processing\automation.cpp" "%T%\processing\process.cpp" "%T%\processing\processcontextrequirements.cpp" ^
  "%T%\processing\processformat.cpp" "%T%\processing\processinputoverwriting.cpp" "%T%\processing\processtail.cpp" ^
  "%T%\processing\processthreaded.cpp" "%T%\processing\silenceflags.cpp" "%T%\processing\silenceprocessing.cpp" ^
  "%T%\processing\speakerarrangement.cpp" "%T%\processing\variableblocksize.cpp" ^
  "%T%\state\bypasspersistence.cpp" "%T%\state\invalidstatetransition.cpp" ^
  "%T%\state\repeatidenticalstatetransition.cpp" "%T%\state\validstatetransition.cpp" ^
  "%T%\testbase.cpp" "%T%\unit\checkunitstructure.cpp" "%T%\unit\scanprograms.cpp" "%T%\unit\scanunits.cpp" ^
  "%T%\vsttestsuite.cpp" "%S%\public.sdk\source\vst\utility\testing.cpp" ^
  || exit /b 1
link /nologo /OUT:"%OBJ%\validator.exe" "%OBJ%\validator\*.obj" "%OBJ%\hosting\vst3hosting.lib" "%OBJ%\sdk\vst3sdk.lib" ^
  user32.lib ole32.lib shell32.lib advapi32.lib uuid.lib || exit /b 1
:done
echo built the tests in %OBJ%
exit /b 0
