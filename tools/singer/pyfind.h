// pyfind.h - where VoiceForge is, which Python runs its singer, and starting hidden processes.
#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <string>

namespace vfs {

std::wstring modulePath();   // this plugin file
std::wstring moduleDir();    // its folder

// The VoiceForge folder (the one holding the voiceforge package), in this order:
//   1. %VOICEFORGE_HOME%;
//   2. a folder above this plugin file (the plugin left inside the VoiceForge folder);
//   3. folder= in the [voiceforge] section of "VoiceForge Singer.ini" in the plugin's Resources folder
//      (tools\singer\install.cmd writes it when it copies the plugin into the VST3 folder).
// Empty when none is found; `why` then says what was tried.
std::wstring findVoiceForge(std::wstring &why);

struct PythonFound {
    std::wstring exe;        // python.exe to start (without a window)
    std::wstring origin;     // where it was found
    std::wstring version;    // "3.14.0"
};

// A Python 3.9 or newer with numpy, looked for as VoiceForge.exe does (tools/launcher): %VOICEFORGE_PYTHON%,
// [python] path= in VoiceForge.ini in the VoiceForge folder, the py launcher, the registry, PATH. Each is
// tried with a quick hidden check. The answer is kept for the other plugins in this FL Studio. `cancel`
// (an event, may be null) stops the search. False with `why` when none works.
bool findPython(const std::wstring &voiceforgeDir, HANDLE cancel, PythonFound &out, std::wstring &why);

// The environment for the singer: this process's, with PYTHONPATH starting with the VoiceForge folder and
// without PYTHONHOME (a program that embeds its own Python may have set it). A CreateProcessW block.
std::wstring singerEnvironment(const std::wstring &voiceforgeDir);

// Appends one argument to a command line, quoted by the MSVCRT rules.
void appendArg(std::wstring &cmd, const std::wstring &arg);

// Starts a process with no window that inherits only the given handles (stdin, stdout, stderr; any may
// be null for NUL), suspended when `suspended`. False with GetLastError() set when it cannot start.
bool startHidden(const std::wstring &cmdline, const std::wstring &cwd, const std::wstring *env, HANDLE in,
                 HANDLE out, HANDLE err, bool suspended, PROCESS_INFORMATION &pi);

bool fileExists(const std::wstring &p);
bool dirExists(const std::wstring &p);

}  // namespace vfs
