@echo off
rem Drives the REAL msttssyn.dll (byte-identical copy in build\) as an oracle.
rem   1) info + exhaustive Tree_Lookup over every (phone,left,right,wp) of each voice
rem   2) the engine's own segmenting + AltUnits pipeline over generated phrases
rem Output: Decompiled\research_out\ms_cart\<voice>_oracle*.{bin,txt}, <voice>_pipeline_*.txt
rem Read-only use of the voices; no registry, no installation.
setlocal
set X=G:\MS Agent Beginner Pack V2\Voices\Decompiled\extracted
set OUT=G:\MS Agent Beginner Pack V2\Voices\Decompiled\research_out\ms_cart
set EXE=%~dp0build\cart_oracle.exe
set DLL=%~dp0build\msttssyn.dll
set PY=py -I "%~dp0..\tools\make_phrases.py"
call :one sam "%X%\vSamVoiceInstaller\sam.vce"
call :one female "%X%\vMaryVoiceInstaller\female.vce"
call :one male "%X%\vMikeVoiceInstaller\male.vce"
goto :eof
:one
"%EXE%" "%DLL%" %2 info > "%OUT%\%1_oracle_info.txt"
"%EXE%" "%DLL%" %2 exhaustive "%OUT%\%1_oracle.bin"
%PY% %1 "%OUT%\%1_pipeline_phrases.txt" 400
"%EXE%" "%DLL%" %2 pipeline "%OUT%\%1_pipeline_phrases.txt" "%OUT%\%1_pipeline_oracle.txt"
echo %1 done
goto :eof
