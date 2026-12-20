// pyfind.cpp - finding VoiceForge and Python, starting hidden processes (pyfind.h).
#include "pyfind.h"

#include <algorithm>
#include <mutex>
#include <vector>

#include "jsonw.h"

namespace vfs {

bool fileExists(const std::wstring &p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

bool dirExists(const std::wstring &p) {
    DWORD a = GetFileAttributesW(p.c_str());
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

static std::wstring join(const std::wstring &a, const std::wstring &b) {
    if (a.empty()) return b;
    wchar_t last = a.back();
    return (last == L'\\' || last == L'/') ? a + b : a + L"\\" + b;
}

static std::wstring parentOf(const std::wstring &p) {
    size_t s = p.find_last_of(L"\\/");
    if (s == std::wstring::npos) return std::wstring();
    if (s == 2 && p.size() > 1 && p[1] == L':') return p.substr(0, 3);   // "C:\"
    return p.substr(0, s);
}

static std::wstring trimmed(std::wstring s) {
    const wchar_t *ws = L" \t\r\n\"";
    size_t a = s.find_first_not_of(ws);
    if (a == std::wstring::npos) return std::wstring();
    size_t b = s.find_last_not_of(ws);
    return s.substr(a, b - a + 1);
}

static std::wstring expanded(const std::wstring &s) {
    wchar_t buf[4096];
    DWORD n = ExpandEnvironmentStringsW(s.c_str(), buf, 4096);
    return (n && n <= 4096) ? std::wstring(buf) : s;
}

static std::wstring envVar(const wchar_t *name) {
    wchar_t buf[4096];
    DWORD n = GetEnvironmentVariableW(name, buf, 4096);
    return (n && n < 4096) ? std::wstring(buf, n) : std::wstring();
}

// The text of a small settings file: UTF-16 with its byte order mark, UTF-8 (install.cmd writes that), or
// the ANSI code page (what Notepad once wrote).
static std::wstring textOf(const std::wstring &path) {
    HANDLE f = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING, 0,
                           nullptr);
    if (f == INVALID_HANDLE_VALUE) return std::wstring();
    char buf[65536];
    DWORD n = 0;
    ReadFile(f, buf, sizeof(buf), &n, nullptr);
    CloseHandle(f);
    if (n >= 2 && (unsigned char)buf[0] == 0xFF && (unsigned char)buf[1] == 0xFE)
        return std::wstring(reinterpret_cast<const wchar_t *>(buf + 2), (n - 2) / 2);
    const char *p = buf;
    if (n >= 3 && (unsigned char)buf[0] == 0xEF && (unsigned char)buf[1] == 0xBB && (unsigned char)buf[2] == 0xBF) {
        p += 3;
        n -= 3;
    }
    for (UINT cp : {(UINT)CP_UTF8, (UINT)CP_ACP}) {
        DWORD flags = cp == CP_UTF8 ? MB_ERR_INVALID_CHARS : 0;
        int w = MultiByteToWideChar(cp, flags, p, (int)n, nullptr, 0);
        if (w <= 0 && n) continue;
        std::wstring out((size_t)w, L'\0');
        if (w) MultiByteToWideChar(cp, flags, p, (int)n, &out[0], w);
        return out;
    }
    return std::wstring();
}

// key= in [section] of an .ini file (names compared without case).
static std::wstring iniValue(const std::wstring &ini, const wchar_t *section, const wchar_t *key) {
    if (!fileExists(ini)) return std::wstring();
    std::wstring text = textOf(ini), cur;
    size_t a = 0;
    while (a < text.size()) {
        size_t b = text.find(L'\n', a);
        if (b == std::wstring::npos) b = text.size();
        std::wstring line = trimmed(text.substr(a, b - a));
        a = b + 1;
        if (line.empty() || line[0] == L';' || line[0] == L'#') continue;
        if (line[0] == L'[') {
            size_t e = line.find(L']');
            cur = trimmed(line.substr(1, e == std::wstring::npos ? std::wstring::npos : e - 1));
            continue;
        }
        size_t eq = line.find(L'=');
        if (eq == std::wstring::npos || _wcsicmp(cur.c_str(), section) != 0) continue;
        if (_wcsicmp(trimmed(line.substr(0, eq)).c_str(), key) == 0) return trimmed(line.substr(eq + 1));
    }
    return std::wstring();
}

std::wstring modulePath() {
    HMODULE h = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(&modulePath), &h);
    wchar_t buf[4096];
    DWORD n = GetModuleFileNameW(h, buf, 4096);
    return (n && n < 4096) ? std::wstring(buf, n) : std::wstring();
}

std::wstring moduleDir() { return parentOf(modulePath()); }

static bool isVoiceForge(const std::wstring &dir) {
    return !dir.empty() && fileExists(join(dir, L"voiceforge\\singer\\__main__.py"));
}

std::wstring findVoiceForge(std::wstring &why) {
    why.clear();
    std::wstring env = trimmed(envVar(L"VOICEFORGE_HOME"));
    if (!env.empty()) {
        env = expanded(env);
        if (isVoiceForge(env)) return env;
        why += L"VOICEFORGE_HOME is set to " + env + L", but that folder has no voiceforge\\singer. ";
    }
    std::wstring d = moduleDir();
    for (int i = 0; i < 10 && !d.empty(); i++) {
        if (isVoiceForge(d)) return d;
        std::wstring up = parentOf(d);
        if (up == d) break;
        d = up;
    }
    // ...\VoiceForge Singer.vst3\Contents\x86_64-win\VoiceForge Singer.vst3 -> ...\Contents\Resources
    std::wstring ini = join(parentOf(moduleDir()), L"Resources\\VoiceForge Singer.ini");
    std::wstring folder = iniValue(ini, L"voiceforge", L"folder");
    if (!folder.empty()) {
        folder = expanded(folder);
        if (isVoiceForge(folder)) return folder;
        why += L"VoiceForge Singer.ini names " + folder +
               L", but that folder has no voiceforge\\singer (was VoiceForge moved? Run tools\\singer\\install.cmd "
               L"from your VoiceForge folder again). ";
    } else {
        why += L"The plugin does not know where VoiceForge is: run tools\\singer\\install.cmd from your VoiceForge "
               L"folder. ";
    }
    return std::wstring();
}

void appendArg(std::wstring &cmd, const std::wstring &arg) {
    if (!cmd.empty()) cmd += L' ';
    if (!arg.empty() && arg.find_first_of(L" \t\n\v\"") == std::wstring::npos) {
        cmd += arg;
        return;
    }
    cmd += L'"';
    for (size_t i = 0;; i++) {
        size_t slashes = 0;
        while (i < arg.size() && arg[i] == L'\\') { i++; slashes++; }
        if (i >= arg.size()) {
            cmd.append(slashes * 2, L'\\');
            break;
        } else if (arg[i] == L'"') {
            cmd.append(slashes * 2 + 1, L'\\');
            cmd += L'"';
        } else {
            cmd.append(slashes, L'\\');
            cmd += arg[i];
        }
    }
    cmd += L'"';
}

std::wstring singerEnvironment(const std::wstring &voiceforgeDir) {
    std::vector<std::wstring> vars;
    std::wstring oldPath;
    if (LPWCH block = GetEnvironmentStringsW()) {
        for (const wchar_t *p = block; *p; p += wcslen(p) + 1) {
            std::wstring v(p);
            std::wstring name = v.substr(0, v.find(L'=', 1));
            if (!_wcsicmp(name.c_str(), L"PYTHONHOME")) continue;
            if (!_wcsicmp(name.c_str(), L"PYTHONPATH")) {
                oldPath = v.substr(name.size() + 1);
                continue;
            }
            vars.push_back(v);
        }
        FreeEnvironmentStringsW(block);
    }
    vars.push_back(L"PYTHONPATH=" + voiceforgeDir + (oldPath.empty() ? L"" : L";" + oldPath));
    // CreateProcessW wants the block sorted by name, case-insensitively ("=C:" entries first)
    std::sort(vars.begin(), vars.end(), [](const std::wstring &a, const std::wstring &b) {
        return _wcsicmp(a.c_str(), b.c_str()) < 0;
    });
    std::wstring out;
    for (auto &v : vars) {
        out += v;
        out += L'\0';
    }
    out += L'\0';
    return out;
}

bool startHidden(const std::wstring &cmdline, const std::wstring &cwd, const std::wstring *env, HANDLE in,
                 HANDLE out, HANDLE err, bool suspended, PROCESS_INFORMATION &pi) {
    SECURITY_ATTRIBUTES sa = {sizeof(sa), nullptr, TRUE};
    HANDLE nul = CreateFileW(L"NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa,
                             OPEN_EXISTING, 0, nullptr);
    if (!in) in = nul;
    if (!out) out = nul;
    if (!err) err = nul;
    // only these handles are inherited (not whatever else the host has made inheritable)
    HANDLE list[3];
    int nl = 0;
    for (HANDLE h : {in, out, err}) {
        bool seen = false;
        for (int i = 0; i < nl; i++) seen = seen || list[i] == h;
        if (!seen && h && h != INVALID_HANDLE_VALUE) list[nl++] = h;
    }
    SIZE_T size = 0;
    InitializeProcThreadAttributeList(nullptr, 1, 0, &size);
    std::vector<char> attrMem(size);
    auto attrs = reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(attrMem.data());
    bool ok = InitializeProcThreadAttributeList(attrs, 1, 0, &size) &&
              UpdateProcThreadAttribute(attrs, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, list, nl * sizeof(HANDLE), nullptr,
                                        nullptr);
    STARTUPINFOEXW si = {};
    si.StartupInfo.cb = sizeof(si);
    si.StartupInfo.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
    si.StartupInfo.wShowWindow = SW_HIDE;
    si.StartupInfo.hStdInput = in;
    si.StartupInfo.hStdOutput = out;
    si.StartupInfo.hStdError = err;
    si.lpAttributeList = attrs;
    std::wstring cmd = cmdline;                       // CreateProcessW may write into it
    DWORD flags = CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT |
                  (suspended ? CREATE_SUSPENDED : 0);
    DWORD lastErr = 0;
    if (ok) {
        ok = CreateProcessW(nullptr, &cmd[0], nullptr, nullptr, TRUE, flags,
                            env ? (LPVOID)env->c_str() : nullptr, cwd.empty() ? nullptr : cwd.c_str(),
                            &si.StartupInfo, &pi) != 0;
        if (!ok) lastErr = GetLastError();
        DeleteProcThreadAttributeList(attrs);
    } else {
        lastErr = GetLastError();
    }
    if (nul != INVALID_HANDLE_VALUE) CloseHandle(nul);
    if (!ok) SetLastError(lastErr);
    return ok;
}

// ---------------------------------------------------------------------------------------- Python
namespace {

struct Candidate {
    std::wstring exe, prefix, origin;
    double version = 0;
};

// exit codes: 0 fine, 3 older than 3.9, 4 no numpy; it prints sys.executable|version
const wchar_t *PROBE =
    L"import sys, importlib.util as u; "
    L"c = 3 if sys.version_info < (3, 9) else 4 if u.find_spec('numpy') is None else 0; "
    L"sys.stdout and sys.stdout.write((sys.executable or '') + '|' + sys.version.split()[0]); sys.exit(c)";

std::mutex g_lock;
std::wstring g_foundFor;      // the VoiceForge folder the cached answer is for
PythonFound g_found;

double tagVersion(const wchar_t *tag) {
    int major = 0, minor = 0;
    if (swscanf_s(tag, L"%d.%d", &major, &minor) < 1) return 0;
    return major + minor / 100.0;
}

void addCandidate(std::vector<Candidate> &c, const std::wstring &exe, const wchar_t *prefix, const wchar_t *origin,
                  double version) {
    if (exe.empty() || exe.find(L"\\WindowsApps\\") != std::wstring::npos || !fileExists(exe)) return;
    for (auto &x : c)
        if (!_wcsicmp(x.exe.c_str(), exe.c_str()) && x.prefix == prefix) return;
    c.push_back(Candidate{exe, prefix, origin, version});
}

void addRegistry(std::vector<Candidate> &c, HKEY root, REGSAM view, const wchar_t *origin) {
    HKEY core;
    if (RegOpenKeyExW(root, L"Software\\Python\\PythonCore", 0, KEY_READ | view, &core) != ERROR_SUCCESS) return;
    std::vector<Candidate> found;
    for (DWORD i = 0; i < 64; i++) {
        wchar_t tag[128];
        DWORD tl = 128;
        if (RegEnumKeyExW(core, i, tag, &tl, nullptr, nullptr, nullptr, nullptr) != ERROR_SUCCESS) break;
        double v = tagVersion(tag);
        if (v < 3.09) continue;
        HKEY ip;
        if (RegOpenKeyExW(core, (std::wstring(tag) + L"\\InstallPath").c_str(), 0, KEY_READ | view, &ip) !=
            ERROR_SUCCESS)
            continue;
        wchar_t val[4096];
        DWORD type, sz = sizeof(val);
        std::wstring exe;
        if (RegQueryValueExW(ip, L"ExecutablePath", nullptr, &type, (BYTE *)val, &sz) == ERROR_SUCCESS &&
            type == REG_SZ) {
            exe = val;
        } else {
            sz = sizeof(val);
            if (RegQueryValueExW(ip, nullptr, nullptr, &type, (BYTE *)val, &sz) == ERROR_SUCCESS && type == REG_SZ)
                exe = join(val, L"python.exe");
        }
        RegCloseKey(ip);
        if (!exe.empty()) found.push_back(Candidate{exe, L"", origin, v});
    }
    RegCloseKey(core);
    std::stable_sort(found.begin(), found.end(),
                     [](const Candidate &a, const Candidate &b) { return a.version > b.version; });
    for (auto &f : found) addCandidate(c, f.exe, L"", origin, f.version);
}

void addFromPath(std::vector<Candidate> &c, const wchar_t *name) {
    wchar_t p[4096];
    if (SearchPathW(nullptr, name, nullptr, 4096, p, nullptr)) addCandidate(c, p, L"", L"PATH", 0);
}

// Runs the probe. Returns its exit code (1000+ when it could not run); `out` gets what it printed.
DWORD probe(const Candidate &c, const std::wstring &dir, const std::wstring &env, HANDLE cancel, std::string &out) {
    std::wstring cmd;
    appendArg(cmd, c.exe);
    if (!c.prefix.empty()) appendArg(cmd, c.prefix);
    appendArg(cmd, L"-X");
    appendArg(cmd, L"utf8");
    appendArg(cmd, L"-c");
    appendArg(cmd, PROBE);
    SECURITY_ATTRIBUTES sa = {sizeof(sa), nullptr, TRUE};
    HANDLE rd = nullptr, wr = nullptr;
    if (!CreatePipe(&rd, &wr, &sa, 1 << 16)) return 1000;
    SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    PROCESS_INFORMATION pi = {};
    bool ok = startHidden(cmd, dir, &env, nullptr, wr, nullptr, false, pi);
    CloseHandle(wr);
    if (!ok) {
        CloseHandle(rd);
        return 1000;
    }
    CloseHandle(pi.hThread);
    // read while it runs (it writes very little), then wait for its exit code
    char buf[4096];
    DWORD got = 0;
    out.clear();
    HANDLE waits[2] = {pi.hProcess, cancel};
    DWORD w = WaitForMultipleObjects(cancel ? 2 : 1, waits, FALSE, 60000);
    DWORD code = 1001;
    if (w == WAIT_OBJECT_0) {
        GetExitCodeProcess(pi.hProcess, &code);
    } else {
        TerminateProcess(pi.hProcess, 1002);
        WaitForSingleObject(pi.hProcess, 2000);
        code = (w == WAIT_OBJECT_0 + 1) ? 1003 : 1002;
    }
    while (ReadFile(rd, buf, sizeof(buf), &got, nullptr) && got) out.append(buf, got);
    CloseHandle(rd);
    CloseHandle(pi.hProcess);
    return code;
}

}  // namespace

bool findPython(const std::wstring &voiceforgeDir, HANDLE cancel, PythonFound &out, std::wstring &why) {
    {
        std::lock_guard<std::mutex> g(g_lock);
        if (!g_found.exe.empty() && !_wcsicmp(g_foundFor.c_str(), voiceforgeDir.c_str()) && fileExists(g_found.exe)) {
            out = g_found;
            return true;
        }
    }
    why.clear();
    std::vector<Candidate> c;
    std::wstring named[2], namedOrigin[2];
    std::wstring env = trimmed(envVar(L"VOICEFORGE_PYTHON"));
    if (!env.empty()) { named[0] = expanded(env); namedOrigin[0] = L"VOICEFORGE_PYTHON"; }
    std::wstring ini = iniValue(join(voiceforgeDir, L"VoiceForge.ini"), L"python", L"path");
    if (!ini.empty()) { named[1] = expanded(ini); namedOrigin[1] = L"VoiceForge.ini"; }
    for (int i = 0; i < 2; i++) {
        if (named[i].empty()) continue;
        std::wstring p = named[i];
        if (dirExists(p)) {
            std::wstring e = join(p, L"python.exe");
            if (!fileExists(e)) e = join(p, L"pythonw.exe");
            p = e;
        }
        if (!fileExists(p)) {
            why += namedOrigin[i] + L" names " + named[i] + L", which does not exist. ";
            continue;
        }
        addCandidate(c, p, L"", namedOrigin[i].c_str(), 99);
    }
    wchar_t buf[4096];
    if (SearchPathW(nullptr, L"py.exe", nullptr, 4096, buf, nullptr)) addCandidate(c, buf, L"-3", L"the py launcher", 50);
    addRegistry(c, HKEY_CURRENT_USER, KEY_WOW64_64KEY, L"the registry (this user)");
    addRegistry(c, HKEY_LOCAL_MACHINE, KEY_WOW64_64KEY, L"the registry (all users)");
    addRegistry(c, HKEY_LOCAL_MACHINE, KEY_WOW64_32KEY, L"the registry (32-bit)");
    addFromPath(c, L"python.exe");
    addFromPath(c, L"pythonw.exe");
    if (c.empty()) {
        why += L"No Python was found. Install Python 3.9 or newer from python.org, then run: py -m pip install numpy";
        return false;
    }
    std::wstring envBlock = singerEnvironment(voiceforgeDir);
    for (auto &cand : c) {
        if (cancel && WaitForSingleObject(cancel, 0) == WAIT_OBJECT_0) {
            why = L"cancelled";
            return false;
        }
        std::string printed;
        DWORD code = probe(cand, voiceforgeDir, envBlock, cancel, printed);
        if (code == 0) {
            std::wstring text = fromUtf8(printed);
            size_t bar = text.rfind(L'|');
            std::wstring exe = trimmed(bar == std::wstring::npos ? text : text.substr(0, bar));
            PythonFound f;
            f.version = bar == std::wstring::npos ? L"" : trimmed(text.substr(bar + 1));
            f.origin = cand.origin;
            // start python.exe itself (not the py launcher; not pythonw.exe, so its helpers share its hidden console)
            if (exe.empty() || !fileExists(exe)) exe = cand.exe;
            size_t s = exe.find_last_of(L"\\/");
            std::wstring base = s == std::wstring::npos ? exe : exe.substr(s + 1);
            if (!_wcsicmp(base.c_str(), L"pythonw.exe")) {
                std::wstring twin = join(parentOf(exe), L"python.exe");
                if (fileExists(twin)) exe = twin;
            }
            f.exe = exe;
            out = f;
            std::lock_guard<std::mutex> g(g_lock);
            g_found = f;
            g_foundFor = voiceforgeDir;
            return true;
        }
        if (code == 1003) {
            why = L"cancelled";
            return false;
        }
        std::wstring reason = code == 3 ? L"is older than 3.9"
                              : code == 4 ? L"has no numpy (run: \"" + cand.exe + L"\" -m pip install numpy)"
                                          : L"did not run its check (exit code " + std::to_wstring(code) + L")";
        why += L"The Python from " + cand.origin + L" (" + cand.exe + L") " + reason + L". ";
    }
    return false;
}

}  // namespace vfs
