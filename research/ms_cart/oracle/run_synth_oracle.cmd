@echo off
rem Builds the synthetic stream folders (tools\synth_tests.py build) and runs the real engine on them.
setlocal
set ROOT=G:\MS Agent Beginner Pack V2\Voices\Decompiled\research_out\ms_cart\synthetic
set EXE=%~dp0build\cart_oracle.exe
set DLL=%~dp0build\msttssyn.dll
py -I "%~dp0..\tools\synth_tests.py" build "%ROOT%"
for %%C in (trivial symbolic flags2 flags3 altops) do (
  "%EXE%" "%DLL%" "%ROOT%\%%C" info > "%ROOT%\%%C\oracle_info.txt"
  "%EXE%" "%DLL%" "%ROOT%\%%C" exhaustive2 "%ROOT%\%%C\oracle.bin" 1
)
"%EXE%" "%DLL%" "%ROOT%\stateid" info > "%ROOT%\stateid\oracle_info.txt"
"%EXE%" "%DLL%" "%ROOT%\stateid" exhaustive2 "%ROOT%\stateid\oracle.bin" 2
"%EXE%" "%DLL%" "%ROOT%\altops" pipeline "%ROOT%\altops\phrases.txt" "%ROOT%\altops\pipeline_oracle.txt"
"%EXE%" "%DLL%" "%ROOT%\authored" info > "%ROOT%\authored\oracle_info.txt"
"%EXE%" "%DLL%" "%ROOT%\authored" exhaustive2 "%ROOT%\authored\oracle.bin" 1
"%EXE%" "%DLL%" "%ROOT%\authored" pipeline "%ROOT%\authored\phrases.txt" "%ROOT%\authored\pipeline_oracle.txt"
py -I "%~dp0..\tools\synth_tests.py" check "%ROOT%"
