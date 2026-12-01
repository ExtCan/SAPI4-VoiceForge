/*
 * VoiceForge.exe - starts the VoiceForge desktop program (python -m voiceforge gui).
 *
 * A small Win32 GUI-subsystem program, so double-clicking it in Explorer opens no console window.
 * It must sit in the VoiceForge folder, next to the "voiceforge" package folder.
 *
 * 1. Finds a Python >= 3.9 that has numpy and tkinter, trying in this order:
 *      %VOICEFORGE_PYTHON%                       (python.exe, pythonw.exe or the folder holding them)
 *      VoiceForge.ini next to the exe            ([python] path=...)
 *      pyw.exe -3                                (the Python launcher)
 *      HKCU / HKLM Software\Python\PythonCore\*\InstallPath (newest first, 64- and 32-bit views)
 *      pythonw.exe / python.exe on PATH          (Microsoft Store aliases are skipped)
 *    Each candidate is tested with a hidden "-c" probe that only looks for the modules
 *    (importlib.util.find_spec), so the test is quick.
 *    A Python named by VOICEFORGE_PYTHON or VoiceForge.ini that does not exist or fails the probe is
 *    reported, not silently skipped: the reason goes to the launch log, a warning box offers to start
 *    with the Python found next (OK) or to stop (Cancel), and when nothing works the final message
 *    names the setting and what is wrong with it.
 * 2. Starts  "<pythonw>" -m voiceforge gui [the exe's own arguments]  with the current folder and
 *    PYTHONPATH set to the exe folder, and VOICEFORGE_EXE = this exe (the program gives its window
 *    this exe as the relaunch command, so "Pin to taskbar" pins VoiceForge.exe, not pythonw.exe);
 *    stdout/stderr go to %TEMP%\VoiceForge-launch.log (or %VOICEFORGE_LAUNCH_LOG%).
 * 3. Waits until the program window appears (at most 20 s). When Python or numpy is missing, or
 *    the program exits with an error before its window appears, a MessageBox says what to do.
 *
 * Build: build.cmd (MSVC). Nothing here writes the registry or any system folder.
 */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdlib.h>
#include <wchar.h>

#define BIG 4096
#define MAX_CAND 48

typedef struct {
    wchar_t exe[BIG];      /* interpreter used for the probe */
    wchar_t gui[BIG];      /* windowed interpreter used to start the program (pythonw.exe / pyw.exe) */
    wchar_t prefix[16];    /* extra first argument, "-3" for the py launcher */
    wchar_t origin[64];    /* where it was found, for messages */
    double version;        /* from the registry tag when known, for sorting */
} Candidate;

static Candidate g_cand[MAX_CAND];
static int g_ncand = 0;

/* Pythons the user named explicitly (VOICEFORGE_PYTHON, VoiceForge.ini) and what is wrong with them */
typedef struct {
    wchar_t origin[64];    /* "VOICEFORGE_PYTHON" or "VoiceForge.ini" */
    wchar_t path[BIG];     /* as given (after expanding %VARS%) */
    wchar_t why[256];      /* empty while it is fine */
    int cand;              /* index in g_cand, -1 when it never became a candidate */
} UserPython;
static UserPython g_user[2];
static int g_nuser = 0;
static wchar_t g_dir[BIG];   /* folder of VoiceForge.exe, no trailing backslash */
static wchar_t g_log[BIG];

static const wchar_t *TITLE = L"VoiceForge";

/* ------------------------------------------------------------------------------------------ util */
static int file_exists(const wchar_t *p) {
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && !(a & FILE_ATTRIBUTE_DIRECTORY);
}

static int dir_exists(const wchar_t *p) {
    DWORD a = GetFileAttributesW(p);
    return a != INVALID_FILE_ATTRIBUTES && (a & FILE_ATTRIBUTE_DIRECTORY);
}

static void join(wchar_t *out, size_t n, const wchar_t *a, const wchar_t *b) {
    size_t la = wcslen(a);
    wcsncpy_s(out, n, a, _TRUNCATE);
    if (la && a[la - 1] != L'\\' && a[la - 1] != L'/')
        wcsncat_s(out, n, L"\\", _TRUNCATE);
    wcsncat_s(out, n, b, _TRUNCATE);
}

static void dirname_of(wchar_t *p) {
    wchar_t *s = wcsrchr(p, L'\\');
    if (s) *s = 0;
}

static const wchar_t *basename_of(const wchar_t *p) {
    const wchar_t *s = wcsrchr(p, L'\\');
    return s ? s + 1 : p;
}

static void trim(wchar_t *s) {
    size_t n = wcslen(s);
    while (n && (s[n - 1] == L' ' || s[n - 1] == L'\t' || s[n - 1] == L'"' || s[n - 1] == L'\r' || s[n - 1] == L'\n'))
        s[--n] = 0;
    size_t i = 0;
    while (s[i] == L' ' || s[i] == L'\t' || s[i] == L'"') i++;
    if (i) memmove(s, s + i, (wcslen(s + i) + 1) * sizeof(wchar_t));
}

/* Append one argument to a command line with the MSVCRT quoting rules (handles spaces, quotes
 * and trailing backslashes). */
static void append_arg(wchar_t *cmd, size_t n, const wchar_t *arg) {
    size_t len = wcslen(cmd);
    if (len) wcsncat_s(cmd, n, L" ", _TRUNCATE);
    if (*arg && !wcspbrk(arg, L" \t\n\v\"")) {
        wcsncat_s(cmd, n, arg, _TRUNCATE);
        return;
    }
    wcsncat_s(cmd, n, L"\"", _TRUNCATE);
    for (const wchar_t *p = arg;; p++) {
        unsigned slashes = 0;
        while (*p == L'\\') { p++; slashes++; }
        if (!*p) {
            for (unsigned i = 0; i < slashes * 2; i++) wcsncat_s(cmd, n, L"\\", _TRUNCATE);
            break;
        } else if (*p == L'"') {
            for (unsigned i = 0; i < slashes * 2 + 1; i++) wcsncat_s(cmd, n, L"\\", _TRUNCATE);
            wcsncat_s(cmd, n, L"\"", _TRUNCATE);
        } else {
            for (unsigned i = 0; i < slashes; i++) wcsncat_s(cmd, n, L"\\", _TRUNCATE);
            wchar_t c[2] = {*p, 0};
            wcsncat_s(cmd, n, c, _TRUNCATE);
        }
    }
    wcsncat_s(cmd, n, L"\"", _TRUNCATE);
}

static void fail(const wchar_t *msg) {
    MessageBoxW(NULL, msg, TITLE, MB_OK | MB_ICONERROR | MB_SETFOREGROUND);
}

/* ------------------------------------------------------------------------------------ candidates */
/* Returns the candidate's index, or -1 when it was not added (missing, a Store alias, the list is full);
 * an interpreter that is already in the list returns its existing index. */
static int add_candidate(const wchar_t *exe, const wchar_t *prefix, const wchar_t *origin, double version) {
    if (g_ncand >= MAX_CAND || !exe || !*exe) return -1;
    if (wcsstr(exe, L"\\WindowsApps\\")) return -1;         /* Store alias: may open the Store instead */
    if (!file_exists(exe)) return -1;
    for (int i = 0; i < g_ncand; i++)
        if (!_wcsicmp(g_cand[i].exe, exe) && !wcscmp(g_cand[i].prefix, prefix)) return i;
    Candidate *c = &g_cand[g_ncand++];
    wcsncpy_s(c->exe, BIG, exe, _TRUNCATE);
    wcsncpy_s(c->prefix, 16, prefix, _TRUNCATE);
    wcsncpy_s(c->origin, 64, origin, _TRUNCATE);
    c->version = version;
    /* the windowed twin: pythonw.exe next to python.exe, pyw.exe next to py.exe */
    wcsncpy_s(c->gui, BIG, exe, _TRUNCATE);
    const wchar_t *b = basename_of(exe);
    wchar_t twin[BIG];
    wcsncpy_s(twin, BIG, exe, _TRUNCATE);
    dirname_of(twin);
    if (!_wcsicmp(b, L"python.exe")) {
        join(c->gui, BIG, twin, L"pythonw.exe");
        if (!file_exists(c->gui)) wcsncpy_s(c->gui, BIG, exe, _TRUNCATE);
    } else if (!_wcsicmp(b, L"py.exe")) {
        join(c->gui, BIG, twin, L"pyw.exe");
        if (!file_exists(c->gui)) wcsncpy_s(c->gui, BIG, exe, _TRUNCATE);
    }
    return g_ncand - 1;
}

/* A path given by the user: an exe, or a folder holding pythonw.exe / python.exe. It is remembered,
 * with the reason when it cannot be used, so that a wrong setting is reported instead of skipped. */
static void add_user_path(const wchar_t *raw, const wchar_t *origin) {
    wchar_t p[BIG], q[BIG];
    wcsncpy_s(p, BIG, raw, _TRUNCATE);
    trim(p);
    if (!*p || g_nuser >= 2) return;
    if (!ExpandEnvironmentStringsW(p, q, BIG)) wcsncpy_s(q, BIG, p, _TRUNCATE);
    UserPython *u = &g_user[g_nuser++];
    wcsncpy_s(u->origin, 64, origin, _TRUNCATE);
    wcsncpy_s(u->path, BIG, q, _TRUNCATE);
    u->why[0] = 0;
    u->cand = -1;
    if (dir_exists(q)) {
        wchar_t e[BIG];
        join(e, BIG, q, L"python.exe");
        if (!file_exists(e)) join(e, BIG, q, L"pythonw.exe");
        if (!file_exists(e)) {
            wcsncpy_s(u->why, 256, L"that folder has no python.exe or pythonw.exe", _TRUNCATE);
            return;
        }
        u->cand = add_candidate(e, L"", origin, 99);
    } else if (!file_exists(q)) {
        wcsncpy_s(u->why, 256, L"that file does not exist", _TRUNCATE);
        return;
    } else if (wcsstr(q, L"\\WindowsApps\\")) {
        wcsncpy_s(u->why, 256, L"it is a Microsoft Store alias, which VoiceForge does not use (give the real python.exe)",
                  _TRUNCATE);
        return;
    } else {
        u->cand = add_candidate(q, L"", origin, 99);
    }
    if (u->cand < 0) wcsncpy_s(u->why, 256, L"it cannot be used", _TRUNCATE);
}

/* The reason a probe exit code means, for a user-named Python. */
static void probe_reason(DWORD code, wchar_t *why, size_t n) {
    if (code == 3) wcsncpy_s(why, n, L"it is older than Python 3.9", _TRUNCATE);
    else if (code == 4) wcsncpy_s(why, n, L"numpy is not installed in it (run: <that python> -m pip install numpy)",
                                  _TRUNCATE);
    else if (code == 5) wcsncpy_s(why, n, L"it has no Tkinter", _TRUNCATE);
    else swprintf_s(why, n, L"it did not run its check (exit code %lu)", code);
}

/* Lines about user-named Pythons that cannot be used ("" when there are none). */
static void user_problems(wchar_t *out, size_t n) {
    out[0] = 0;
    for (int i = 0; i < g_nuser; i++) {
        if (!g_user[i].why[0]) continue;
        wchar_t line[BIG + 512];
        swprintf_s(line, BIG + 512, L"%s is set to:\n    %s\nbut %s.\n\n", g_user[i].origin, g_user[i].path,
                   g_user[i].why);
        wcsncat_s(out, n, line, _TRUNCATE);
    }
}

static double tag_version(const wchar_t *tag) {
    /* "3.12", "3.12-32", "3.9" -> 3.12, 3.09 ... (minor / 100) */
    int major = 0, minor = 0;
    if (swscanf_s(tag, L"%d.%d", &major, &minor) < 1) return 0;
    return major + minor / 100.0;
}

static void add_registry(HKEY root, REGSAM view, const wchar_t *origin) {
    HKEY core;
    Candidate found[32];
    int nf = 0;
    if (RegOpenKeyExW(root, L"Software\\Python\\PythonCore", 0, KEY_READ | view, &core) != ERROR_SUCCESS) return;
    for (DWORD i = 0; nf < 32; i++) {
        wchar_t tag[128];
        DWORD tl = 128;
        if (RegEnumKeyExW(core, i, tag, &tl, NULL, NULL, NULL, NULL) != ERROR_SUCCESS) break;
        double v = tag_version(tag);
        if (v < 3.09) continue;
        wchar_t sub[256];
        swprintf_s(sub, 256, L"%s\\InstallPath", tag);
        HKEY ip;
        if (RegOpenKeyExW(core, sub, 0, KEY_READ | view, &ip) != ERROR_SUCCESS) continue;
        wchar_t val[BIG];
        DWORD type, sz = sizeof(val);
        val[0] = 0;
        if (RegQueryValueExW(ip, L"ExecutablePath", NULL, &type, (BYTE *)val, &sz) != ERROR_SUCCESS || type != REG_SZ) {
            sz = sizeof(val);
            if (RegQueryValueExW(ip, NULL, NULL, &type, (BYTE *)val, &sz) == ERROR_SUCCESS && type == REG_SZ) {
                wchar_t d[BIG];
                wcsncpy_s(d, BIG, val, _TRUNCATE);
                join(val, BIG, d, L"python.exe");
            } else {
                val[0] = 0;
            }
        }
        RegCloseKey(ip);
        if (val[0]) {
            wcsncpy_s(found[nf].exe, BIG, val, _TRUNCATE);
            found[nf].version = v;
            nf++;
        }
    }
    RegCloseKey(core);
    /* newest first */
    for (int a = 0; a < nf; a++)
        for (int b = a + 1; b < nf; b++)
            if (found[b].version > found[a].version) {
                Candidate t = found[a]; found[a] = found[b]; found[b] = t;
            }
    for (int a = 0; a < nf; a++) add_candidate(found[a].exe, L"", origin, found[a].version);
}

static void add_from_path(const wchar_t *name) {
    wchar_t p[BIG];
    if (SearchPathW(NULL, name, NULL, BIG, p, NULL)) add_candidate(p, L"", L"PATH", 0);
}

static void collect(void) {
    wchar_t buf[BIG];
    if (GetEnvironmentVariableW(L"VOICEFORGE_PYTHON", buf, BIG)) add_user_path(buf, L"VOICEFORGE_PYTHON");
    wchar_t ini[BIG];
    join(ini, BIG, g_dir, L"VoiceForge.ini");
    if (file_exists(ini) && GetPrivateProfileStringW(L"python", L"path", L"", buf, BIG, ini))
        add_user_path(buf, L"VoiceForge.ini");
    if (SearchPathW(NULL, L"py.exe", NULL, BIG, buf, NULL)) add_candidate(buf, L"-3", L"the py launcher", 50);
    add_registry(HKEY_CURRENT_USER, KEY_WOW64_64KEY, L"the registry (this user)");
    add_registry(HKEY_LOCAL_MACHINE, KEY_WOW64_64KEY, L"the registry (all users)");
    add_registry(HKEY_LOCAL_MACHINE, KEY_WOW64_32KEY, L"the registry (32-bit)");
    add_from_path(L"python.exe");
    add_from_path(L"pythonw.exe");
}

/* ----------------------------------------------------------------------------------------- probe */
/* exit codes of the probe: 0 ok, 3 too old, 4 numpy missing, 5 tkinter missing, other = broken.
 * It also prints sys.executable, so that a Python found through the py launcher is then started
 * directly (its pythonw.exe), not through pyw.exe. */
static const wchar_t *PROBE =
    L"import sys, importlib.util as u; "
    L"c = 3 if sys.version_info < (3, 9) else 4 if u.find_spec('numpy') is None "
    L"else 5 if u.find_spec('tkinter') is None else 0; "
    L"sys.stdout and sys.stdout.write(sys.executable or ''); sys.exit(c)";

static DWORD probe(Candidate *c) {
    wchar_t cmd[BIG * 2] = L"";
    append_arg(cmd, BIG * 2, c->exe);
    if (*c->prefix) append_arg(cmd, BIG * 2, c->prefix);
    append_arg(cmd, BIG * 2, L"-X");
    append_arg(cmd, BIG * 2, L"utf8");
    append_arg(cmd, BIG * 2, L"-c");
    append_arg(cmd, BIG * 2, PROBE);
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE rd = NULL, wr = NULL;
    if (!CreatePipe(&rd, &wr, &sa, 1 << 16)) rd = wr = NULL;
    if (rd) SetHandleInformation(rd, HANDLE_FLAG_INHERIT, 0);
    STARTUPINFOW si = {sizeof(si)};
    PROCESS_INFORMATION pi;
    si.dwFlags = STARTF_USESHOWWINDOW | (wr ? STARTF_USESTDHANDLES : 0);
    si.wShowWindow = SW_HIDE;
    si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    si.hStdOutput = wr;
    si.hStdError = wr;
    BOOL ok = CreateProcessW(NULL, cmd, NULL, NULL, wr != NULL, CREATE_NO_WINDOW, NULL, g_dir, &si, &pi);
    if (wr) CloseHandle(wr);
    if (!ok) {
        if (rd) CloseHandle(rd);
        return 1000;
    }
    DWORD code = 1001;
    if (WaitForSingleObject(pi.hProcess, 60000) == WAIT_OBJECT_0) GetExitCodeProcess(pi.hProcess, &code);
    else TerminateProcess(pi.hProcess, 1002);
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    if (rd) {
        char out[BIG];
        DWORD got = 0, total = 0;
        while (total < sizeof(out) - 1 && ReadFile(rd, out + total, (DWORD)(sizeof(out) - 1 - total), &got, NULL) && got)
            total += got;
        out[total] = 0;
        CloseHandle(rd);
        if (code == 0 && total) {
            wchar_t real[BIG], w[BIG], dir[BIG];
            if (MultiByteToWideChar(CP_UTF8, 0, out, -1, real, BIG)) {
                trim(real);
                wcsncpy_s(dir, BIG, real, _TRUNCATE);
                dirname_of(dir);
                join(w, BIG, dir, L"pythonw.exe");
                if (file_exists(w)) {                     /* start this interpreter directly */
                    wcsncpy_s(c->gui, BIG, w, _TRUNCATE);
                    c->prefix[0] = 0;
                }
            }
        }
    }
    return code;
}

/* ------------------------------------------------------------------------------------------ start */
typedef struct { DWORD pid; int found; } WinSearch;

static BOOL CALLBACK find_window(HWND h, LPARAM lp) {
    WinSearch *s = (WinSearch *)lp;
    DWORD pid = 0;
    GetWindowThreadProcessId(h, &pid);
    if (pid == s->pid && IsWindowVisible(h) && GetWindow(h, GW_OWNER) == NULL) {
        s->found = 1;
        return FALSE;
    }
    return TRUE;
}

static void log_tail(wchar_t *out, size_t n) {
    out[0] = 0;
    HANDLE f = CreateFileW(g_log, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL, OPEN_EXISTING, 0, NULL);
    if (f == INVALID_HANDLE_VALUE) return;
    LARGE_INTEGER size;
    GetFileSizeEx(f, &size);
    LONGLONG start = size.QuadPart > 1500 ? size.QuadPart - 1500 : 0;
    LARGE_INTEGER pos;
    pos.QuadPart = start;
    SetFilePointerEx(f, pos, NULL, FILE_BEGIN);
    char buf[1600];
    DWORD got = 0;
    ReadFile(f, buf, sizeof(buf) - 1, &got, NULL);
    CloseHandle(f);
    buf[got] = 0;
    MultiByteToWideChar(CP_UTF8, 0, buf, -1, out, (int)n);
}

static int start_gui(const Candidate *c, int argc, wchar_t **argv) {
    /* PYTHONPATH = exe folder (+ the old value) */
    wchar_t old[BIG], pp[BIG * 2];
    DWORD n = GetEnvironmentVariableW(L"PYTHONPATH", old, BIG);
    wcsncpy_s(pp, BIG * 2, g_dir, _TRUNCATE);
    if (n && n < BIG) {
        wcsncat_s(pp, BIG * 2, L";", _TRUNCATE);
        wcsncat_s(pp, BIG * 2, old, _TRUNCATE);
    }
    SetEnvironmentVariableW(L"PYTHONPATH", pp);
    SetEnvironmentVariableW(L"VOICEFORGE_LAUNCHER", L"1");
    {                                             /* for the window's relaunch command (taskbar pinning) */
        wchar_t self[BIG];
        DWORD m = GetModuleFileNameW(NULL, self, BIG);
        if (m && m < BIG) SetEnvironmentVariableW(L"VOICEFORGE_EXE", self);
    }

    static wchar_t cmd[32768];
    cmd[0] = 0;
    append_arg(cmd, 32768, c->gui);
    if (*c->prefix) append_arg(cmd, 32768, c->prefix);
    append_arg(cmd, 32768, L"-m");
    append_arg(cmd, 32768, L"voiceforge");
    append_arg(cmd, 32768, L"gui");
    for (int i = 1; i < argc; i++) append_arg(cmd, 32768, argv[i]);

    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE logf = CreateFileW(g_log, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &sa, CREATE_ALWAYS,
                              FILE_ATTRIBUTE_NORMAL, NULL);
    STARTUPINFOW si = {sizeof(si)};
    if (logf != INVALID_HANDLE_VALUE) {
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
        si.hStdOutput = logf;
        si.hStdError = logf;
    }
    if (logf != INVALID_HANDLE_VALUE) {             /* first lines of the log: which Python, and why */
        static wchar_t head[BIG * 4];
        static char utf8[BIG * 12];
        wchar_t probs[BIG * 3];
        user_problems(probs, BIG * 3);
        swprintf_s(head, BIG * 4, L"VoiceForge.exe: starting %s (found through %s)\r\n%s%s", c->gui, c->origin,
                   probs[0] ? L"VoiceForge.exe: skipped a Python you named:\r\n" : L"", probs);
        int len = WideCharToMultiByte(CP_UTF8, 0, head, -1, utf8, (int)sizeof(utf8), NULL, NULL);
        DWORD wrote = 0;
        if (len > 1) WriteFile(logf, utf8, (DWORD)(len - 1), &wrote, NULL);
    }
    PROCESS_INFORMATION pi;
    BOOL ok = CreateProcessW(NULL, cmd, NULL, NULL, logf != INVALID_HANDLE_VALUE, 0, NULL, g_dir, &si, &pi);
    if (logf != INVALID_HANDLE_VALUE) CloseHandle(logf);
    if (!ok) {
        wchar_t msg[BIG * 2];
        swprintf_s(msg, BIG * 2, L"Could not start Python:\n%s\n\n(Windows error %lu)", c->gui, GetLastError());
        fail(msg);
        return 1;
    }
    CloseHandle(pi.hThread);
    AllowSetForegroundWindow(pi.dwProcessId);
    /* wait for the window (or an early exit) */
    WinSearch s = {pi.dwProcessId, 0};
    for (int t = 0; t < 200; t++) {
        if (WaitForSingleObject(pi.hProcess, 100) == WAIT_OBJECT_0) break;
        EnumWindows(find_window, (LPARAM)&s);
        if (s.found) break;
    }
    DWORD code = STILL_ACTIVE;
    GetExitCodeProcess(pi.hProcess, &code);
    CloseHandle(pi.hProcess);
    if (code != STILL_ACTIVE && code != 0) {
        wchar_t tail[1700], msg[BIG * 2];
        log_tail(tail, 1700);
        swprintf_s(msg, BIG * 2,
                   L"VoiceForge stopped while starting (exit code %lu).\n\nPython: %s\n\nLast lines of %s:\n\n%s",
                   code, c->gui, g_log, tail[0] ? tail : L"(empty)");
        fail(msg);
        return 1;
    }
    return 0;
}

/* ------------------------------------------------------------------------------------------- main */
int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show) {
    (void)inst; (void)prev; (void)cmdline; (void)show;
    wchar_t self[BIG];
    DWORD n = GetModuleFileNameW(NULL, self, BIG);
    if (!n || n >= BIG) {
        fail(L"Cannot find out where VoiceForge.exe is.");
        return 1;
    }
    wcsncpy_s(g_dir, BIG, self, _TRUNCATE);
    dirname_of(g_dir);
    wchar_t tmp[BIG];
    if (!GetTempPathW(BIG, tmp)) wcsncpy_s(tmp, BIG, g_dir, _TRUNCATE);
    join(g_log, BIG, tmp, L"VoiceForge-launch.log");
    {
        wchar_t custom[BIG];
        DWORD m = GetEnvironmentVariableW(L"VOICEFORGE_LAUNCH_LOG", custom, BIG);
        if (m && m < BIG) wcsncpy_s(g_log, BIG, custom, _TRUNCATE);
    }

    wchar_t pkg[BIG];
    join(pkg, BIG, g_dir, L"voiceforge\\__init__.py");
    if (!file_exists(pkg)) {
        wchar_t msg[BIG * 2];
        swprintf_s(msg, BIG * 2,
                   L"VoiceForge.exe must stay in the VoiceForge folder, next to the \"voiceforge\" folder.\n\n"
                   L"It is in:\n%s\n\nMove it back (or make a shortcut to it instead of a copy).", g_dir);
        fail(msg);
        return 1;
    }
    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);

    collect();
    int numpy_missing = -1, too_old = -1, tk_missing = -1;
    static wchar_t problems[BIG * 3];
    for (int i = 0; i < g_ncand; i++) {
        DWORD code = probe(&g_cand[i]);
        if (code != 0) {
            for (int u = 0; u < g_nuser; u++)
                if (g_user[u].cand == i && !g_user[u].why[0]) probe_reason(code, g_user[u].why, 256);
        }
        if (code == 0) {
            user_problems(problems, BIG * 3);
            if (problems[0]) {                  /* a wrong VOICEFORGE_PYTHON / ini: say so before falling back */
                wchar_t warn[BIG * 4];
                swprintf_s(warn, BIG * 4,
                           L"%sVoiceForge can start with this Python instead:\n    %s\n(found through %s)\n\n"
                           L"Fix or remove the setting above to stop this message. Start VoiceForge now?",
                           problems, g_cand[i].exe, g_cand[i].origin);
                if (MessageBoxW(NULL, warn, TITLE, MB_OKCANCEL | MB_ICONWARNING | MB_SETFOREGROUND) != IDOK) {
                    if (argv) LocalFree(argv);
                    return 3;
                }
            }
            int rc = start_gui(&g_cand[i], argv ? argc : 0, argv);
            if (argv) LocalFree(argv);
            return rc;
        }
        if (code == 4 && numpy_missing < 0) numpy_missing = i;
        else if (code == 3 && too_old < 0) too_old = i;
        else if (code == 5 && tk_missing < 0) tk_missing = i;
    }
    if (argv) LocalFree(argv);

    wchar_t msg[BIG * 3];
    user_problems(problems, BIG * 3);
    if (problems[0]) {                          /* the user's own setting is what is wrong: lead with it */
        swprintf_s(msg, BIG * 3,
                   L"%sNo other Python 3.9 or newer with numpy and Tkinter was found either.\n\n"
                   L"Point the setting to a working python.exe (or the folder that holds it), or remove it and "
                   L"install Python from https://www.python.org, then run:  py -m pip install numpy",
                   problems);
    } else if (numpy_missing >= 0) {
        const Candidate *c = &g_cand[numpy_missing];
        swprintf_s(msg, BIG * 3,
                   L"VoiceForge needs the numpy package, which this Python does not have:\n\n%s%s%s\n(found through %s)\n\n"
                   L"Install it from a command prompt with:\n\n    \"%s\"%s%s -m pip install numpy\n\n"
                   L"then start VoiceForge again.",
                   c->exe, *c->prefix ? L" " : L"", c->prefix, c->origin, c->exe, *c->prefix ? L" " : L"", c->prefix);
    } else if (tk_missing >= 0) {
        swprintf_s(msg, BIG * 3,
                   L"VoiceForge needs Tkinter, which this Python does not include:\n\n%s\n\n"
                   L"Install Python from python.org (Tcl/Tk is part of the standard installer), then numpy "
                   L"(py -m pip install numpy).", g_cand[tk_missing].exe);
    } else if (too_old >= 0) {
        swprintf_s(msg, BIG * 3,
                   L"VoiceForge needs Python 3.9 or newer; the Python found is older:\n\n%s\n\n"
                   L"Install a current Python from python.org, then run:  py -m pip install numpy",
                   g_cand[too_old].exe);
    } else {
        swprintf_s(msg, BIG * 3,
                   L"VoiceForge needs Python 3.9 or newer with numpy, and none was found%s.\n\n"
                   L"1. Install Python from https://www.python.org (tick \"Add python.exe to PATH\").\n"
                   L"2. In a command prompt run:  py -m pip install numpy\n"
                   L"3. Start VoiceForge.exe again.\n\n"
                   L"If Python is installed somewhere unusual, set the VOICEFORGE_PYTHON environment variable to its "
                   L"python.exe, or create VoiceForge.ini next to VoiceForge.exe with:\n\n[python]\npath=C:\\path\\to\\python.exe",
                   g_ncand ? L" that works (every candidate failed its check)" : L"");
    }
    fail(msg);
    return 2;
}
