@echo off
rem Remove the VoiceForge Singer plugin from the VST3 folder (what install.cmd put there).
rem Run it as administrator (right-click uninstall.cmd, "Run as administrator"). FL Studio projects that use
rem the plugin keep their notes and lyrics; they sing again once it is installed again.
rem "uninstall.cmd /q" does not wait for a key at the end.
setlocal EnableExtensions
set "VST3=%CommonProgramW6432%"
if not defined VST3 set "VST3=%CommonProgramFiles%"
set "DEST=%VST3%\VST3\VoiceForge Singer.vst3"
if exist "%DEST%" goto present
echo VoiceForge Singer is not installed ("%DEST%" does not exist).
goto end
:present
fltmc >nul 2>&1
if errorlevel 1 goto notadmin
rmdir /s /q "%DEST%"
if exist "%DEST%" goto inuse
echo VoiceForge Singer was removed from "%DEST%".
goto end
:notadmin
echo Run this as administrator: right-click uninstall.cmd and choose "Run as administrator".
goto failed
:inuse
echo "%DEST%" could not be removed completely: a program has the plugin open.
echo Close FL Studio (and any other program using VoiceForge Singer) and run uninstall.cmd again.
:failed
if /i not "%~1"=="/q" pause
exit /b 1
:end
if /i not "%~1"=="/q" pause
exit /b 0
