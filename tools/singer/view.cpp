// view.cpp - the plugin's window (view.h).
#include "view.h"

#include <commctrl.h>
#include <commdlg.h>
#include <shellapi.h>

#include <algorithm>
#include <cmath>

#include "jsonw.h"
#include "plugin.h"
#include "pyfind.h"
#include "resource.h"

using namespace Steinberg;

namespace vfs {

namespace {

const wchar_t *kClass = L"VoiceForgeSingerView";

enum {
    IDC_TITLE = 200, IDC_MANUAL, IDC_STATUS, IDC_VOICE_L, IDC_VOICE, IDC_VOICE_FILE, IDC_RANGE, IDC_LYRICS_L,
    IDC_LYRICS, IDC_LYRICS_WIN, IDC_SYL, IDC_RUNOUT_L, IDC_RUNOUT, IDC_LAT_L, IDC_LAT, IDC_LAT_INFO, IDC_SINGING,
    IDC_VOWEL_L, IDC_VOWEL, IDC_LEARNED, IDC_FORGET, IDC_RESTART, IDC_LOG, IDC_VOICES, IDC_PROBLEMS,
    IDC_PARAM = 300,                 // + 3 * i: label, slider, value
};
enum { TIMER_LYRICS = 1, TIMER_PARAMS = 2 };

// slider columns: (params, then the default vowel at the bottom of the second)
const char *kColumn1[] = {"vibrato_cents", "vibrato_rate", "vibrato_delay", "glide", "transpose"};
const char *kColumn2[] = {"consonant_scale", "smoothness", "volume", "a4"};

HMODULE thisModule() {
    HMODULE h = nullptr;
    GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                       reinterpret_cast<LPCWSTR>(&thisModule), &h);
    return h;
}

// The common controls 6 activation context of this DLL's manifest (singer.rc), made once.
HANDLE actCtx() {
    static HANDLE ctx = INVALID_HANDLE_VALUE;
    static bool made = false;
    if (!made) {
        made = true;
        ACTCTXW ac = {sizeof(ac)};
        ac.dwFlags = ACTCTX_FLAG_HMODULE_VALID | ACTCTX_FLAG_RESOURCE_NAME_VALID;
        ac.hModule = thisModule();
        ac.lpResourceName = MAKEINTRESOURCEW(2);
        ctx = CreateActCtxW(&ac);
    }
    return ctx;
}

struct ActCtxScope {
    ULONG_PTR cookie = 0;
    bool on = false;
    ActCtxScope() {
        HANDLE c = actCtx();
        if (c != INVALID_HANDLE_VALUE) on = ActivateActCtx(c, &cookie) != 0;
    }
    ~ActCtxScope() {
        if (on) DeactivateActCtx(0, cookie);
    }
};

std::wstring crlf(const std::wstring &s) {          // "\n" -> "\r\n" for an edit control
    std::wstring o;
    for (size_t i = 0; i < s.size(); i++) {
        if (s[i] == L'\n' && (i == 0 || s[i - 1] != L'\r')) o += L'\r';
        o += s[i];
    }
    return o;
}

std::wstring lf(const std::wstring &s) {            // "\r\n" -> "\n"
    std::wstring o;
    for (wchar_t c : s)
        if (c != L'\r') o += c;
    return o;
}

std::wstring windowText(HWND h) {
    int n = GetWindowTextLengthW(h);
    std::wstring s((size_t)n + 1, L'\0');
    GetWindowTextW(h, &s[0], n + 1);
    s.resize((size_t)n);
    return s;
}

std::wstring fmt(double v, int decimals) {
    wchar_t b[64];
    swprintf_s(b, L"%.*f", decimals, v);
    return b;
}

// The label of a voice key that is not in the singer's list.
std::wstring keyLabel(const std::string &key) {
    std::wstring k = fromUtf8(key);
    auto starts = [&](const wchar_t *p) { return _wcsnicmp(k.c_str(), p, wcslen(p)) == 0; };
    if (starts(L"wavesynth:")) return L"Wave Synth: " + k.substr(10);
    if (starts(L"ms:")) {
        std::wstring n = k.substr(3);
        if (!n.empty()) n[0] = (wchar_t)towupper(n[0]);
        return L"Microsoft: " + n;
    }
    if (starts(L"truvoice:")) return L"TruVoice: " + k.substr(9);
    if (starts(L"tts3000:")) return L"TTS3000: " + k.substr(8);
    size_t s = k.find_last_of(L"\\/");
    return s == std::wstring::npos ? k : k.substr(s + 1);
}

std::wstring itemLabel(const VoiceItem &v) {
    std::wstring label = fromUtf8(v.label.empty() ? v.key : v.label);
    if (v.group == "Microsoft") return L"Microsoft: " + label;
    if (v.group == "Your voices") return L"Your voice: " + label;
    if (v.group == "Your characters") return L"Your character: " + label;
    if (v.group == "Wave Synth" && label.rfind(L"Wave Synth", 0) != 0) return L"Wave Synth: " + label;   // (a .wsv file)
    return label;
}

INT_PTR CALLBACK lyricsProc(HWND h, UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_INITDIALOG: {
        SetWindowLongPtrW(h, DWLP_USER, lp);
        auto *text = reinterpret_cast<std::wstring *>(lp);
        SetDlgItemTextW(h, IDC_DLG_LYRICS, crlf(*text).c_str());
        SetFocus(GetDlgItem(h, IDC_DLG_LYRICS));
        return FALSE;
    }
    case WM_COMMAND:
        if (LOWORD(wp) == IDOK) {
            auto *text = reinterpret_cast<std::wstring *>(GetWindowLongPtrW(h, DWLP_USER));
            *text = lf(windowText(GetDlgItem(h, IDC_DLG_LYRICS)));
            EndDialog(h, IDOK);
            return TRUE;
        }
        if (LOWORD(wp) == IDCANCEL) {
            EndDialog(h, IDCANCEL);
            return TRUE;
        }
        break;
    }
    return FALSE;
}

}  // namespace

SingerView::SingerView(SingerPlugin *plugin) : m_plugin(plugin) {
    ViewRect r(0, 0, kWidth, kHeight);
    setRect(r);
    m_plugin->viewOpened(this);
}

SingerView::~SingerView() {
    destroy();
    m_plugin->viewGone(this);
}

tresult PLUGIN_API SingerView::isPlatformTypeSupported(FIDString type) {
    return (type && strcmp(type, kPlatformTypeHWND) == 0) ? kResultTrue : kResultFalse;
}

tresult PLUGIN_API SingerView::setContentScaleFactor(ScaleFactor factor) {
    if (factor < 0.5f || factor > 4.0f) return kResultFalse;
    m_hostScale = true;
    if (std::fabs(factor - m_scale) < 1e-3) return kResultOk;
    m_scale = factor;
    if (m_hwnd) {                                  // build it again at the new size
        HWND parent = GetParent(m_hwnd);
        destroy();
        systemWindow = parent;
        create();
    }
    return kResultOk;
}

tresult PLUGIN_API SingerView::getSize(ViewRect *size) {
    if (!size) return kInvalidArgument;
    *size = ViewRect(0, 0, px(kWidth), px(kHeight));
    return kResultOk;
}

tresult PLUGIN_API SingerView::onSize(ViewRect *newSize) {
    if (newSize) rect = *newSize;
    return kResultOk;
}

tresult PLUGIN_API SingerView::attached(void *parent, FIDString type) {
    if (!parent || isPlatformTypeSupported(type) != kResultTrue) return kResultFalse;
    systemWindow = parent;
    if (!m_hostScale) {
        UINT dpi = GetDpiForWindow((HWND)parent);
        if (dpi) m_scale = dpi / 96.0;
    }
    create();
    return m_hwnd ? kResultOk : kResultFalse;
}

tresult PLUGIN_API SingerView::removed() {
    destroy();
    return CPluginView::removed();
}

// ------------------------------------------------------------------------------------------ building
void SingerView::create() {
    ActCtxScope scope;
    INITCOMMONCONTROLSEX icc = {sizeof(icc), ICC_BAR_CLASSES | ICC_STANDARD_CLASSES | ICC_WIN95_CLASSES};
    InitCommonControlsEx(&icc);
    HINSTANCE inst = thisModule();
    WNDCLASSEXW wc = {sizeof(wc)};
    if (!GetClassInfoExW(inst, kClass, &wc)) {
        wc = WNDCLASSEXW{sizeof(wc)};
        wc.lpfnWndProc = wndProc;
        wc.hInstance = inst;
        wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
        wc.hbrBackground = GetSysColorBrush(COLOR_BTNFACE);
        wc.lpszClassName = kClass;
        RegisterClassExW(&wc);
    }
    m_hwnd = CreateWindowExW(WS_EX_CONTROLPARENT, kClass, L"VoiceForge Singer", WS_CHILD | WS_VISIBLE | WS_CLIPCHILDREN,
                             0, 0, px(kWidth), px(kHeight), (HWND)systemWindow, nullptr, inst, this);
    if (!m_hwnd) return;
    // fonts: the system's message font at this size
    NONCLIENTMETRICSW ncm = {sizeof(ncm)};
    UINT dpi = (UINT)std::lround(96 * m_scale);
    SystemParametersInfoForDpi(SPI_GETNONCLIENTMETRICS, sizeof(ncm), &ncm, 0, dpi);
    m_font = CreateFontIndirectW(&ncm.lfMessageFont);
    LOGFONTW bold = ncm.lfMessageFont;
    bold.lfWeight = FW_BOLD;
    bold.lfHeight = bold.lfHeight * 13 / 10;
    m_bold = CreateFontIndirectW(&bold);
    m_tip = CreateWindowExW(WS_EX_TOPMOST, TOOLTIPS_CLASSW, nullptr, WS_POPUP | TTS_ALWAYSTIP | TTS_NOPREFIX, 0, 0, 0,
                            0, m_hwnd, nullptr, inst, nullptr);
    if (m_tip) {
        SendMessageW(m_tip, TTM_SETMAXTIPWIDTH, 0, px(420));
        SendMessageW(m_tip, TTM_SETDELAYTIME, TTDT_AUTOPOP, 30000);
        SendMessageW(m_tip, TTM_SETDELAYTIME, TTDT_INITIAL, 400);
    }

    const DWORD lbl = SS_LEFT | SS_NOTIFY, btn = BS_PUSHBUTTON | WS_TABSTOP,
                combo = CBS_DROPDOWNLIST | WS_VSCROLL | WS_TABSTOP;
    HWND t = control(IDC_TITLE, L"STATIC", L"VoiceForge Singer", lbl, 12, 8, 400, 26, nullptr);
    SendMessageW(t, WM_SETFONT, (WPARAM)m_bold, TRUE);
    control(IDC_MANUAL, L"BUTTON", L"Manual", btn, 590, 8, 88, 26,
            L"Open the manual page of this plugin (in VoiceForge).");
    control(IDC_STATUS, L"STATIC", L"", lbl, 12, 38, 666, 36,
            L"What the singer is doing. The singer is VoiceForge itself, running in the background "
            L"(python -m voiceforge.singer serve); it starts a second after the plugin is loaded.");

    control(IDC_VOICE_L, L"STATIC", L"Voice", lbl, 12, 84, 92, 20,
            L"Who sings. Every VoiceForge voice can: Sam, Mary and Mike, your own voices and characters, TruVoice, "
            L"TTS3000 and the Wave Synth's presets.");
    control(IDC_VOICE, L"COMBOBOX", L"", combo, 106, 80, 410, 320,
            L"Who sings: Sam, Mary and Mike, your own voices (.vce) and characters, TruVoice, TTS3000 and the "
            L"Wave Synth's presets. Your recent files from VoiceForge are in the list. A change is heard from the "
            L"next note.");
    control(IDC_VOICE_FILE, L"BUTTON", L"Voice file...", btn, 524, 79, 154, 26,
            L"Sing with a voice file that is not in the list: a .vce voice, a Wave Synth voice (.wsv) or a "
            L"character (.vfchar).");
    control(IDC_RANGE, L"STATIC", L"", lbl, 106, 108, 572, 20,
            L"The notes this voice sings best. Notes outside it are sung too, but may sound strained.");

    control(IDC_LYRICS_L, L"STATIC", L"Lyrics", lbl, 12, 136, 92, 20,
            L"The words the notes sing, one syllable per note.");
    control(IDC_LYRICS, L"EDIT", L"", ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN | WS_VSCROLL | WS_TABSTOP, 106,
            132, 410, 100,
            L"The words. Each note sings the next syllable, in order through the song. Separate words with "
            L"spaces; a hyphen only shows where a word splits (twin-kle); _ holds the last syllable over the next "
            L"note; % leaves the next note silent. If typing here does nothing, use Edit in a window.",
            WS_EX_CLIENTEDGE);
    control(IDC_LYRICS_WIN, L"BUTTON", L"Edit in a window...", btn, 524, 132, 154, 26,
            L"Edit the words in a window of their own (for when FL Studio takes the keys you type here as "
            L"shortcuts).");
    control(IDC_SYL, L"STATIC", L"", lbl, 106, 236, 572, 20,
            L"How many syllables the words have. When the notes outnumber them, see below.");

    control(IDC_RUNOUT_L, L"STATIC", L"When the words run out", lbl, 12, 266, 180, 20,
            L"What the notes sing when there are more notes than syllables.");
    HWND ro = control(IDC_RUNOUT, L"COMBOBOX", L"", combo, 196, 262, 240, 200,
                      L"What the notes sing when there are more notes than syllables: start the lyrics again (a "
                      L"looping pattern keeps singing), the default vowel, or nothing.");
    for (int i = 0; i < kRunOutCount; i++) SendMessageW(ro, CB_ADDSTRING, 0, (LPARAM)kRunOuts[i].label);

    control(IDC_LAT_L, L"STATIC", L"Lookahead", lbl, 12, 298, 92, 20,
            L"How early FL Studio sends the notes. The singer must know where a note ends before it sings the "
            L"consonants in front of the next one.");
    HWND lat = control(IDC_LAT, L"COMBOBOX", L"", combo, 106, 294, 120, 200,
                       L"How early FL Studio sends the notes to the singer. FL Studio delays everything else by "
                       L"the same amount, so the song stays in time; you only notice it as a short wait when "
                       L"you press play, and on notes you play live. Auto picks the shortest that is safe for this "
                       L"voice, these words and this computer. A change is used once FL Studio is stopped.");
    SendMessageW(lat, CB_ADDSTRING, 0, (LPARAM)L"Auto");
    for (int i = 0; i < kLatencyCount; i++)
        SendMessageW(lat, CB_ADDSTRING, 0, (LPARAM)(fmt(kLatencies[i], kLatencies[i] == 0.25 || kLatencies[i] == 0.75 ? 2 : 1) + L" s").c_str());
    control(IDC_LAT_INFO, L"STATIC", L"", lbl, 234, 292, 444, 36,
            L"The lookahead in use. It changes only while FL Studio is stopped, so the song never shifts while "
            L"it plays.");

    HWND sg = control(IDC_SINGING, L"STATIC", L"Singing", lbl, 12, 340, 300, 22,
                      L"How the notes are sung (the same settings as VoiceForge's Sing page). A change is heard from "
                      L"the next note; the learned phrases are sung again with it in the background.");
    SendMessageW(sg, WM_SETFONT, (WPARAM)m_bold, TRUE);
    auto slider = [&](const char *key, int x, int y, int lw, int sw) {
        int i = paramIndex(key);
        const ParamSpec &p = kParams[i];
        control(IDC_PARAM + 3 * i, L"STATIC", p.label, lbl, x, y + 4, lw, 20, p.help);
        HWND s = control(IDC_PARAM + 3 * i + 1, TRACKBAR_CLASSW, L"", TBS_HORZ | TBS_NOTICKS | WS_TABSTOP, x + lw + 2,
                         y, sw, 28, p.help);
        int steps = (int)std::lround((p.max - p.min) / p.step);
        SendMessageW(s, TBM_SETRANGEMIN, FALSE, 0);
        SendMessageW(s, TBM_SETRANGEMAX, FALSE, steps);
        SendMessageW(s, TBM_SETPAGESIZE, 0, std::max(1, steps / 10));
        m_param[i] = s;
        m_paramValue[i] = control(IDC_PARAM + 3 * i + 2, L"STATIC", L"", lbl, x + lw + sw + 4, y + 4, 96, 20, p.help);
    };
    int y = 366;
    for (const char *k : kColumn1) {
        slider(k, 12, y, 108, 140);
        y += 32;
    }
    y = 366;
    for (const char *k : kColumn2) {
        slider(k, 356, y, 112, 130);
        y += 32;
    }
    control(IDC_VOWEL_L, L"STATIC", L"Default vowel", lbl, 356, y + 4, 112, 20,
            L"The vowel sung on notes without words (and when the words run out, if set so).");
    HWND vw = control(IDC_VOWEL, L"COMBOBOX", L"", combo, 470, y, 140, 220,
                      L"The vowel sung on notes without words (and when the words run out, if set so).");
    for (int i = 0; i < kVowelCount; i++) SendMessageW(vw, CB_ADDSTRING, 0, (LPARAM)kVowels[i].label);

    control(IDC_LEARNED, L"STATIC", L"", lbl, 12, 534, 666, 20,
            L"The singer learns the song as FL Studio plays it: from the second time through it sings whole "
            L"phrases, as the Sing page would. The learned notes are saved with your project.");
    control(IDC_FORGET, L"BUTTON", L"Forget the song", btn, 12, 560, 150, 26,
            L"Forget the learned notes (after big changes to the song, or to start clean). The next play learns "
            L"them again.");
    control(IDC_RESTART, L"BUTTON", L"Restart the singer", btn, 170, 560, 150, 26,
            L"Stop the singer and start it again (if it stopped or seems stuck). The learned notes are kept.");
    control(IDC_LOG, L"BUTTON", L"Open the log", btn, 328, 560, 120, 26,
            L"Open the singer's log file: what it did, and any errors.");
    control(IDC_VOICES, L"BUTTON", L"Refresh voices", btn, 456, 560, 130, 26,
            L"Ask VoiceForge for the voice list again (after you made or opened voices in VoiceForge).");
    control(IDC_PROBLEMS, L"EDIT", L"", ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL | WS_VSCROLL, 12, 594, 666, 40,
            L"What went wrong recently (empty when all is well).", WS_EX_CLIENTEDGE);

    m_linkVersion = m_voicesVersion = ~0u;
    m_shownStatus = m_shownLearned = m_shownProblems = m_shownLatInfo = m_shownRange = m_shownSyl = L"\x1";
    loadSettings();
    tick();
}

HWND SingerView::control(int id, const wchar_t *cls, const wchar_t *text, DWORD style, int x, int y, int w, int h,
                         const wchar_t *tip, DWORD exStyle) {
    HWND c = CreateWindowExW(exStyle, cls, text, WS_CHILD | WS_VISIBLE | style, px(x), px(y), px(w), px(h), m_hwnd,
                             (HMENU)(INT_PTR)id, thisModule(), nullptr);
    if (c) {
        SendMessageW(c, WM_SETFONT, (WPARAM)m_font, FALSE);
        if (tip) addTip(c, tip);
    }
    return c;
}

void SingerView::addTip(HWND h, const wchar_t *tip) {
    if (!m_tip) return;
    TOOLINFOW ti = {sizeof(ti)};
    ti.uFlags = TTF_IDISHWND | TTF_SUBCLASS;
    ti.hwnd = m_hwnd;
    ti.uId = (UINT_PTR)h;
    ti.lpszText = const_cast<wchar_t *>(tip);
    SendMessageW(m_tip, TTM_ADDTOOLW, 0, (LPARAM)&ti);
}

void SingerView::destroy() {
    if (m_hwnd) {
        KillTimer(m_hwnd, TIMER_LYRICS);
        KillTimer(m_hwnd, TIMER_PARAMS);
        SetWindowLongPtrW(m_hwnd, GWLP_USERDATA, 0);
        DestroyWindow(m_hwnd);                   // (the tooltip window is owned by it)
        m_hwnd = nullptr;
        m_tip = nullptr;
    }
    if (m_font) DeleteObject(m_font);
    if (m_bold) DeleteObject(m_bold);
    m_font = m_bold = nullptr;
    for (auto &h : m_param) h = nullptr;
    for (auto &h : m_paramValue) h = nullptr;
}

// ------------------------------------------------------------------------------------------ settings
void SingerView::loadSettings() {
    if (!m_hwnd) return;
    m_updating = true;
    Settings s = m_plugin->settings();
    SetDlgItemTextW(m_hwnd, IDC_LYRICS, crlf(fromUtf8(s.lyrics)).c_str());
    int ro = 0;
    for (int i = 0; i < kRunOutCount; i++)
        if (s.runOut == kRunOuts[i].key) ro = i;
    SendDlgItemMessageW(m_hwnd, IDC_RUNOUT, CB_SETCURSEL, ro, 0);
    int li = 0;
    for (int i = 0; i < kLatencyCount; i++)
        if (std::fabs(s.latency - kLatencies[i]) < 1e-6) li = i + 1;
    SendDlgItemMessageW(m_hwnd, IDC_LAT, CB_SETCURSEL, li, 0);
    for (int i = 0; i < kParamCount; i++) {
        const ParamSpec &p = kParams[i];
        SendMessageW(m_param[i], TBM_SETPOS, TRUE, std::lround((s.values[i] - p.min) / p.step));
        showParamValue(i);
    }
    int vi = 0;
    for (int i = 0; i < kVowelCount; i++)
        if (s.vowel == kVowels[i].phone) vi = i;
    SendDlgItemMessageW(m_hwnd, IDC_VOWEL, CB_SETCURSEL, vi, 0);
    fillVoices(true);
    updateEnabled();
    m_updating = false;
}

void SingerView::settingsChanged() { loadSettings(); }

void SingerView::applySettings() {
    if (!m_hwnd || m_updating) return;
    Settings s = m_plugin->settings();
    int vi = (int)SendDlgItemMessageW(m_hwnd, IDC_VOICE, CB_GETCURSEL, 0, 0);
    if (vi >= 0 && vi < (int)m_voiceKeys.size()) s.voice = m_voiceKeys[(size_t)vi];
    s.lyrics = toUtf8(lf(windowText(GetDlgItem(m_hwnd, IDC_LYRICS))));
    int ro = (int)SendDlgItemMessageW(m_hwnd, IDC_RUNOUT, CB_GETCURSEL, 0, 0);
    if (ro >= 0 && ro < kRunOutCount) s.runOut = kRunOuts[ro].key;
    int li = (int)SendDlgItemMessageW(m_hwnd, IDC_LAT, CB_GETCURSEL, 0, 0);
    s.latency = (li >= 1 && li <= kLatencyCount) ? kLatencies[li - 1] : 0.0;
    for (int i = 0; i < kParamCount; i++) {
        const ParamSpec &p = kParams[i];
        double v = p.min + p.step * (double)SendMessageW(m_param[i], TBM_GETPOS, 0, 0);
        v = std::round(v / p.step) * p.step;     // (no 0.30000000000000004)
        double scale = std::pow(10.0, p.decimals + 1);
        s.values[i] = std::min(p.max, std::max(p.min, std::round(v * scale) / scale));
    }
    int wi = (int)SendDlgItemMessageW(m_hwnd, IDC_VOWEL, CB_GETCURSEL, 0, 0);
    if (wi >= 0 && wi < kVowelCount) s.vowel = kVowels[wi].phone;
    m_plugin->changeSettings(s);
    updateEnabled();
}

void SingerView::showParamValue(int i) {
    const ParamSpec &p = kParams[i];
    double v = p.min + p.step * (double)SendMessageW(m_param[i], TBM_GETPOS, 0, 0);
    std::wstring t = fmt(v, p.decimals);
    if (!strcmp(p.key, "transpose") && v > 0) t = L"+" + t;
    if (*p.unit) t += std::wstring(L" ") + p.unit;
    SetWindowTextW(m_paramValue[i], t.c_str());
}

void SingerView::updateEnabled() {
    // smoothness: only the Microsoft engine's voices use it (the Sing page greys it out the same way)
    Settings s = m_plugin->settings();
    int i = paramIndex("smoothness");
    BOOL on = isMicrosoftVoice(s.voice) ? TRUE : FALSE;
    for (int k = 0; k < 3; k++) EnableWindow(GetDlgItem(m_hwnd, IDC_PARAM + 3 * i + k), on);
}

void SingerView::fillVoices(bool force) {
    if (!m_hwnd) return;
    uint32_t ver = 0;
    std::vector<VoiceItem> list = m_plugin->voices(ver);
    if (!force && ver == m_voicesVersion) return;
    HWND cb = GetDlgItem(m_hwnd, IDC_VOICE);
    if (!force && SendMessageW(cb, CB_GETDROPPEDSTATE, 0, 0)) return;   // you are choosing: once the list closes
    m_voicesVersion = ver;
    std::string cur = m_plugin->settings().voice;
    bool was = m_updating;
    m_updating = true;
    SendMessageW(cb, CB_RESETCONTENT, 0, 0);
    m_voiceKeys.clear();
    bool found = false;
    for (auto &v : list) found = found || v.key == cur;
    if (!found) {                                // the project's voice, even when it is not (yet) in the list
        SendMessageW(cb, CB_ADDSTRING, 0, (LPARAM)keyLabel(cur).c_str());
        m_voiceKeys.push_back(cur);
    }
    for (auto &v : list) {
        SendMessageW(cb, CB_ADDSTRING, 0, (LPARAM)itemLabel(v).c_str());
        m_voiceKeys.push_back(v.key);
    }
    for (size_t i = 0; i < m_voiceKeys.size(); i++)
        if (m_voiceKeys[i] == cur) SendMessageW(cb, CB_SETCURSEL, (WPARAM)i, 0);
    m_updating = was;
}

void SingerView::setText(int id, const std::wstring &text, std::wstring &shown) {
    if (text == shown) return;
    shown = text;
    SetDlgItemTextW(m_hwnd, id, text.c_str());
}

// ------------------------------------------------------------------------------------------ the timer
void SingerView::tick() {
    if (!m_hwnd) return;
    Snapshot s = m_plugin->snapshot();
    fillVoices(false);
    if (s.link.version == m_linkVersion && !s.latencyNotTaken) return;
    m_linkVersion = s.link.version;
    const LinkInfo &i = s.link;
    if (!i.folder.empty()) m_folder = i.folder;
    std::wstring status;
    switch (i.state) {
    case kOff: status = L"The singer is not running. It starts when FL Studio turns the plugin on."; break;
    case kWaiting: status = L"The singer starts in a moment."; break;
    case kStarting: status = i.message.empty() ? L"The singer is starting..." : i.message; break;
    case kReady:
        status = L"Ready: " + fromUtf8(i.voice.empty() ? std::string("the voice") : i.voice) + L" sings.";
        if (s.playing) status += s.offline ? L" Exporting: every block waits for the singer." : L" FL Studio plays.";
        break;
    case kFailed: status = L"The singer could not run. " + i.message; break;
    default: status = L"The singer stopped. " + i.message; break;
    }
    setText(IDC_STATUS, status, m_shownStatus);
    std::wstring range = i.range.empty() ? L"" : L"Sings best from " + fromUtf8(i.range) + L".";
    setText(IDC_RANGE, range, m_shownRange);
    std::wstring syl;
    if (i.haveStatus)
        syl = i.syllables ? std::to_wstring(i.syllables) + (i.syllables == 1 ? L" syllable." : L" syllables.")
                          : L"No words: every note sings the default vowel.";
    setText(IDC_SYL, syl, m_shownSyl);
    std::wstring lat = L"In use: " + fmt(s.reportedLatency, 2) + L" s";
    if (i.haveStatus && i.autoLatency) lat += L" (auto: measured on this voice, these words and this computer)";
    lat += L".";
    if (s.latencyNotTaken)
        lat += L" FL Studio has not taken the new lookahead yet: stop and start playback, or reload the plugin.";
    setText(IDC_LAT_INFO, lat, m_shownLatInfo);
    std::wstring learned;
    if (i.haveStatus) {
        if (!i.notes)
            learned = L"Nothing learned yet: play the song once in FL Studio.";
        else
            learned = L"Learned: " + std::to_wstring(i.notes) + L" notes in " + std::to_wstring(i.phrases) +
                      L" phrases (" + std::to_wstring(i.phrasesReady) + L" ready to sing whole).";
        learned += L" Notes sung late: " + std::to_wstring(i.late) + L".";
    }
    setText(IDC_LEARNED, learned, m_shownLearned);
    std::wstring problems;
    for (auto &p : i.problems) problems += fromUtf8(p) + L"\r\n";
    for (auto &e : i.errors) problems += fromUtf8(e) + L"\r\n";
    if (s.dropped) problems += L"The singer did not keep up: " + std::to_wstring(s.dropped) + L" blocks were not sent.\r\n";
    if (problems.empty()) problems = L"No problems.";
    setText(IDC_PROBLEMS, problems, m_shownProblems);
}

// ------------------------------------------------------------------------------------------ actions
void SingerView::chooseVoiceFile() {
    wchar_t file[4096] = L"";
    OPENFILENAMEW of = {sizeof(of)};
    of.hwndOwner = m_hwnd;
    of.lpstrFilter = L"VoiceForge voices (*.vce, *.wsv, *.vfchar)\0*.vce;*.wsv;*.vfchar\0All files\0*.*\0";
    of.lpstrFile = file;
    of.nMaxFile = 4096;
    of.lpstrTitle = L"Sing with this voice";
    of.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_HIDEREADONLY;
    if (!GetOpenFileNameW(&of)) return;
    Settings s = m_plugin->settings();
    s.voice = toUtf8(file);
    m_plugin->changeSettings(s);
    fillVoices(true);
    updateEnabled();
}

void SingerView::editLyricsWindow() {
    std::wstring text = lf(windowText(GetDlgItem(m_hwnd, IDC_LYRICS)));
    INT_PTR r;
    {
        ActCtxScope scope;
        r = DialogBoxParamW(thisModule(), MAKEINTRESOURCEW(IDD_LYRICS), m_hwnd, lyricsProc, (LPARAM)&text);
    }
    if (r != IDOK || !m_hwnd) return;
    m_updating = true;
    SetDlgItemTextW(m_hwnd, IDC_LYRICS, crlf(text).c_str());
    m_updating = false;
    KillTimer(m_hwnd, TIMER_LYRICS);
    applySettings();
}

void SingerView::openManual() {
    // VoiceForge's manual, at this plugin's page; without VoiceForge.exe the page's file
    std::wstring folder = m_folder;
    if (folder.empty()) {
        std::wstring why;
        folder = findVoiceForge(why);
    }
    std::wstring exe = folder.empty() ? L"" : folder + L"\\VoiceForge.exe";
    if (!exe.empty() && fileExists(exe)) {
        ShellExecuteW(m_hwnd, L"open", exe.c_str(), L"--page manual --manual fl-studio-singer", folder.c_str(),
                      SW_SHOWNORMAL);
        return;
    }
    std::wstring md = folder.empty() ? L"" : folder + L"\\docs\\manual\\23-fl-studio-singer.md";
    if (!md.empty() && fileExists(md)) {
        ShellExecuteW(m_hwnd, L"open", md.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
        return;
    }
    MessageBoxW(m_hwnd,
                L"The manual is part of VoiceForge (Manual page, \"FL Studio singer\"), which this plugin has not found "
                L"yet. See the singer's status line.",
                L"VoiceForge Singer", MB_OK | MB_ICONINFORMATION);
}

// ------------------------------------------------------------------------------------------ messages
LRESULT CALLBACK SingerView::wndProc(HWND h, UINT msg, WPARAM wp, LPARAM lp) {
    if (msg == WM_NCCREATE) {
        auto *cs = reinterpret_cast<CREATESTRUCTW *>(lp);
        SetWindowLongPtrW(h, GWLP_USERDATA, (LONG_PTR)cs->lpCreateParams);
    }
    auto *self = reinterpret_cast<SingerView *>(GetWindowLongPtrW(h, GWLP_USERDATA));
    if (self && self->m_hwnd == h) return self->handle(msg, wp, lp);
    return DefWindowProcW(h, msg, wp, lp);
}

LRESULT SingerView::handle(UINT msg, WPARAM wp, LPARAM lp) {
    switch (msg) {
    case WM_COMMAND: {
        int id = LOWORD(wp), code = HIWORD(wp);
        if (m_updating) break;
        switch (id) {
        case IDC_MANUAL: openManual(); return 0;
        case IDC_VOICE_FILE: chooseVoiceFile(); return 0;
        case IDC_LYRICS_WIN: editLyricsWindow(); return 0;
        case IDC_FORGET: m_plugin->forgetSong(); return 0;
        case IDC_RESTART: m_plugin->restartSinger(); return 0;
        case IDC_VOICES: m_plugin->refreshVoices(); return 0;
        case IDC_LOG: {
            std::wstring log = m_plugin->logPath();
            if (fileExists(log)) ShellExecuteW(m_hwnd, L"open", log.c_str(), nullptr, nullptr, SW_SHOWNORMAL);
            else MessageBoxW(m_hwnd, (L"There is no log yet:\n" + log).c_str(), L"VoiceForge Singer", MB_OK);
            return 0;
        }
        case IDC_VOICE:
        case IDC_RUNOUT:
        case IDC_LAT:
        case IDC_VOWEL:
            if (code == CBN_SELCHANGE) applySettings();
            return 0;
        case IDC_LYRICS:
            if (code == EN_CHANGE) SetTimer(m_hwnd, TIMER_LYRICS, 800, nullptr);
            else if (code == EN_KILLFOCUS) {
                KillTimer(m_hwnd, TIMER_LYRICS);
                applySettings();
            }
            return 0;
        }
        break;
    }
    case WM_HSCROLL: {
        HWND s = (HWND)lp;
        for (int i = 0; i < kParamCount; i++)
            if (m_param[i] == s) {
                showParamValue(i);
                if (!m_updating) SetTimer(m_hwnd, TIMER_PARAMS, 300, nullptr);
            }
        return 0;
    }
    case WM_TIMER:
        if (wp == TIMER_LYRICS || wp == TIMER_PARAMS) {
            KillTimer(m_hwnd, (UINT_PTR)wp);
            applySettings();
            return 0;
        }
        break;
    case WM_DESTROY:
        KillTimer(m_hwnd, TIMER_LYRICS);
        KillTimer(m_hwnd, TIMER_PARAMS);
        break;
    }
    return DefWindowProcW(m_hwnd, msg, wp, lp);
}

}  // namespace vfs
