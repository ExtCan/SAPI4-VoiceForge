// view.h - the plugin's window: voice, lyrics, lookahead, singing settings, what the singer is doing.
//
// Plain Win32 controls (the look of Windows, a tooltip on every control), laid out at 96 DPI and scaled to
// the screen (the host's content scale, else the window's DPI).
#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>

#include <string>
#include <vector>

#include "pluginterfaces/gui/iplugviewcontentscalesupport.h"
#include "public.sdk/source/common/pluginview.h"

#include "settings.h"

namespace vfs {

class SingerPlugin;

class SingerView : public Steinberg::CPluginView, public Steinberg::IPlugViewContentScaleSupport {
public:
    explicit SingerView(SingerPlugin *plugin);
    ~SingerView() override;

    Steinberg::tresult PLUGIN_API isPlatformTypeSupported(Steinberg::FIDString type) override;
    Steinberg::tresult PLUGIN_API attached(void *parent, Steinberg::FIDString type) override;
    Steinberg::tresult PLUGIN_API removed() override;
    Steinberg::tresult PLUGIN_API getSize(Steinberg::ViewRect *size) override;
    Steinberg::tresult PLUGIN_API onSize(Steinberg::ViewRect *newSize) override;
    Steinberg::tresult PLUGIN_API canResize() override { return Steinberg::kResultFalse; }
    Steinberg::tresult PLUGIN_API setContentScaleFactor(ScaleFactor factor) override;

    OBJ_METHODS(SingerView, CPluginView)
    DEFINE_INTERFACES
        DEF_INTERFACE(Steinberg::IPlugViewContentScaleSupport)
    END_DEFINE_INTERFACES(CPluginView)
    REFCOUNT_METHODS(CPluginView)

    void tick();                 // the plugin's timer (100 ms): show what changed
    void settingsChanged();      // a project was loaded: show its settings

    // the window's logical size at 96 DPI
    static const int kWidth = 690, kHeight = 640;

private:
    SingerPlugin *m_plugin;
    HWND m_hwnd = nullptr, m_tip = nullptr;
    HFONT m_font = nullptr, m_bold = nullptr;
    double m_scale = 1.0;
    bool m_hostScale = false;
    bool m_updating = false;
    uint32_t m_linkVersion = ~0u, m_voicesVersion = ~0u;
    std::vector<std::string> m_voiceKeys;
    std::wstring m_shownStatus, m_shownLearned, m_shownProblems, m_shownLatInfo, m_shownRange, m_shownSyl;
    HWND m_param[kParamCount] = {}, m_paramValue[kParamCount] = {};
    std::wstring m_folder;           // the VoiceForge folder, once the singer found it

    static LRESULT CALLBACK wndProc(HWND h, UINT msg, WPARAM wp, LPARAM lp);
    LRESULT handle(UINT msg, WPARAM wp, LPARAM lp);
    void create();
    void destroy();
    HWND control(int id, const wchar_t *cls, const wchar_t *text, DWORD style, int x, int y, int w, int h,
                 const wchar_t *tip, DWORD exStyle = 0);
    void addTip(HWND h, const wchar_t *tip);
    int px(int v) const { return (int)(v * m_scale + 0.5); }
    void loadSettings();             // controls from the plugin's settings
    void applySettings();            // the plugin's settings from the controls
    void fillVoices(bool force);
    void showParamValue(int i);
    void updateEnabled();
    void setText(int id, const std::wstring &text, std::wstring &shown);
    void chooseVoiceFile();
    void editLyricsWindow();
    void openManual();
};

}  // namespace vfs
