@echo off
rem Install the VoiceForge Singer plugin for FL Studio (and other 64-bit VST3 hosts).
rem
rem Run it as administrator (right-click install.cmd, "Run as administrator"). It copies the plugin bundle
rem "VoiceForge Singer.vst3" from this folder into the VST3 folder (C:\Program Files\Common Files\VST3) and
rem writes into the copy where this VoiceForge folder is (Contents\Resources\VoiceForge Singer.ini), so the
rem plugin can start VoiceForge's singer. Run it again after moving the VoiceForge folder or updating
rem VoiceForge. uninstall.cmd removes the plugin. "install.cmd /q" does not wait for a key at the end.
setlocal EnableExtensions
set "HERE=%~dp0"
set "SRC=%HERE%VoiceForge Singer.vst3"
for %%I in ("%HERE%..\..") do set "VF=%%~fI"
set "VST3=%CommonProgramW6432%"
if not defined VST3 set "VST3=%CommonProgramFiles%"
set "VST3=%VST3%\VST3"
set "DEST=%VST3%\VoiceForge Singer.vst3"
set "INI=%DEST%\Contents\Resources\VoiceForge Singer.ini"

if exist "%SRC%\Contents\x86_64-win\VoiceForge Singer.vst3" goto havebuild
echo The plugin is not built: "%SRC%" has no Contents\x86_64-win\VoiceForge Singer.vst3.
echo Build it with build.cmd (see README.md in this folder), or use a VoiceForge release, which has it built.
goto failed
:havebuild
if exist "%VF%\voiceforge\singer\__main__.py" goto havevf
echo install.cmd must stay in the VoiceForge folder (tools\singer): "%VF%" has no voiceforge\singer.
goto failed
:havevf
rem the VST3 folder is under Program Files: administrator rights are needed
fltmc >nul 2>&1
if errorlevel 1 goto notadmin
if not exist "%VST3%" mkdir "%VST3%"
if exist "%DEST%" rmdir /s /q "%DEST%"
if exist "%DEST%\Contents\x86_64-win\VoiceForge Singer.vst3" goto inuse
xcopy "%SRC%" "%DEST%\" /E /I /Q /Y >nul
if errorlevel 1 goto copyfailed
if not exist "%DEST%\Contents\Resources" mkdir "%DEST%\Contents\Resources"
copy /y "%HERE%LICENSE-VST3-SDK.md" "%DEST%\Contents\Resources\" >nul
rem where VoiceForge is, in UTF-8 (a folder name may have any letters; the for variable keeps & ( ) ! safe)
for /f "tokens=2 delims=:." %%c in ('chcp') do set "OLDCP=%%c"
chcp 65001 >nul
> "%INI%" echo ; written by tools\singer\install.cmd: the VoiceForge folder that this plugin starts its singer from
>> "%INI%" echo [voiceforge]
for %%A in ("%VF%") do >> "%INI%" echo folder=%%~A
if defined OLDCP chcp %OLDCP% >nul
if not exist "%INI%" goto copyfailed
echo.
echo VoiceForge Singer is installed in "%DEST%".
echo It sings with the VoiceForge in "%VF%".
echo.
echo In FL Studio: Options, Manage plugins, Find installed plugins. It is an instrument (a generator):
echo add it to a channel, type the words in its window and draw the notes in the piano roll.
echo The manual's "FL Studio singer" page tells the rest.
goto end

:notadmin
echo Run this as administrator: right-click install.cmd and choose "Run as administrator".
echo (The VST3 folder, "%VST3%", is under Program Files.)
goto failed
:inuse
echo "%DEST%" could not be replaced: a program has the plugin open.
echo Close FL Studio (and any other program using VoiceForge Singer) and run install.cmd again.
goto failed
:copyfailed
echo Copying the plugin into "%DEST%" failed.
:failed
echo The plugin was not installed.
if /i not "%~1"=="/q" pause
exit /b 1
:end
if /i not "%~1"=="/q" pause
exit /b 0
