// sapi4.h - reconstructed subset of the Microsoft Speech API 4.0 "speech.h"
// (text-to-speech and audio-object parts only), written for sapi4render.
//
// No SAPI4 SDK is present on the build machine, so everything here was
// reconstructed and then verified against the installed runtime:
//   * IIDs / CLSIDs: HKCR\WOW6432Node\Interface and \CLSID (names match).
//   * TTSMODEINFOW layout (0xAF0 = 2800 bytes): matches the 2800-byte
//     ModeN REG_BINARY values cached by speech.dll under
//     HKLM\SOFTWARE\WOW6432Node\Voice\TextToSpeech\Engine\{clsid}, and the
//     msttssyn.dll code that ORs TTSFEATURE_PREFERRED into +0xAE4 (dwFeatures)
//     and copies 0xAF0-byte records (msttssyn 0x6367e23f / 0x6367e6c0).
//   * Vtable orders: exercised live against msttssyn.dll (Microsoft TTS),
//     tv_enua.dll (L&H TruVoice) and lhsapi30.dll (L&H TTS3000); see notes.
//
// Only ANSI-free (W) variants are declared; the A variants are not used.
#pragma once
#include <windows.h>
#include <objbase.h>
#include <mmsystem.h>

typedef unsigned __int64 QWORD, *PQWORD;

#define SVFN_LEN        (262)
#define LANG_LEN        (64)
#define TTSI_NAMELEN    SVFN_LEN
#define TTSI_STYLELEN   SVFN_LEN

typedef struct {
    PVOID pData;
    DWORD dwSize;
} SDATA, *PSDATA;

typedef struct {
    LANGID LanguageID;
    WCHAR  szDialect[LANG_LEN];
} LANGUAGEW, *PLANGUAGEW;

typedef enum {
    CHARSET_TEXT           = 0,
    CHARSET_IPAPHONETIC    = 1,
    CHARSET_ENGINEPHONETIC = 2
} VOICECHARSET;

// --- TTS mode description --------------------------------------------------
typedef struct {
    GUID      gEngineID;                    // 0x000
    WCHAR     szMfgName[TTSI_NAMELEN];      // 0x010
    WCHAR     szProductName[TTSI_NAMELEN];  // 0x21C
    GUID      gModeID;                      // 0x428
    WCHAR     szModeName[TTSI_NAMELEN];     // 0x438
    LANGUAGEW language;                     // 0x644 (LANGID) / 0x646 (dialect)
    WCHAR     szSpeaker[TTSI_NAMELEN];      // 0x6C6
    WCHAR     szStyle[TTSI_STYLELEN];       // 0x8D2
    WORD      wGender;                      // 0xADE
    WORD      wAge;                         // 0xAE0
    // 2 bytes padding                      // 0xAE2
    DWORD     dwFeatures;                   // 0xAE4
    DWORD     dwInterfaces;                 // 0xAE8
    DWORD     dwEngineFeatures;             // 0xAEC
} TTSMODEINFOW, *PTTSMODEINFOW;             // sizeof = 0xAF0
static_assert(sizeof(TTSMODEINFOW) == 0xAF0, "TTSMODEINFOW must be 2800 bytes");

typedef struct {
    DWORD dwEngineID, dwMfgName, dwProductName, dwModeID, dwModeName,
          dwLanguage, dwDialect, dwSpeaker, dwStyle, dwGender, dwAge,
          dwFeatures, dwInterfaces, dwEngineFeatures;
} TTSMODEINFORANK, *PTTSMODEINFORANK;

#define GENDER_NEUTRAL  (0)
#define GENDER_FEMALE   (1)
#define GENDER_MALE     (2)

#define TTSFEATURE_ANYWORD        (1u << 0)
#define TTSFEATURE_VOLUME         (1u << 1)
#define TTSFEATURE_SPEED          (1u << 2)
#define TTSFEATURE_PITCH          (1u << 3)
#define TTSFEATURE_TAGGED         (1u << 4)
#define TTSFEATURE_IPAUNICODE     (1u << 5)
#define TTSFEATURE_VISUAL         (1u << 6)
#define TTSFEATURE_WORDPOSITION   (1u << 7)
#define TTSFEATURE_PCOPTIMIZED    (1u << 8)
#define TTSFEATURE_PHONEOPTIMIZED (1u << 9)
#define TTSFEATURE_FIXEDAUDIO     (1u << 10)
#define TTSFEATURE_SINGLEINSTANCE (1u << 11)
#define TTSFEATURE_THREADSAFE     (1u << 12)
#define TTSFEATURE_IPATEXTDATA    (1u << 13)
#define TTSFEATURE_PREFERRED      (1u << 14)
#define TTSFEATURE_TRANSPLANTED   (1u << 15)
#define TTSFEATURE_SAPI4          (1u << 16)

#define TTSI_ILEXPRONOUNCE  (1u << 0)
#define TTSI_ITTSATTRIBUTES (1u << 1)
#define TTSI_ITTSCENTRAL    (1u << 2)
#define TTSI_ITTSDIALOGS    (1u << 3)
#define TTSI_ATTRIBUTES     (1u << 4)
#define TTSI_IATTRIBUTES    (1u << 4)
#define TTSI_ILEXPRONOUNCE2 (1u << 5)

#define TTSDATAFLAG_TAGGED  (1u << 0)

#define TTSBNS_ABORTED      (1u << 0)

#define TTSNSHINT_QUESTION    (1u << 0)
#define TTSNSHINT_STATEMENT   (1u << 1)
#define TTSNSHINT_COMMAND     (1u << 2)
#define TTSNSHINT_EXCLAMATION (1u << 3)
#define TTSNSHINT_EMPHASIS    (1u << 4)

#define TTSNSAC_REALTIME  (0)
#define TTSNSAC_PITCH     (1)
#define TTSNSAC_SPEED     (2)
#define TTSNSAC_VOLUME    (3)

#define TTSATTR_MINPITCH    (0)
#define TTSATTR_MAXPITCH    (0xffff)
#define TTSATTR_MINREALTIME (0)
#define TTSATTR_MAXREALTIME (0xffffffff)
#define TTSATTR_MINSPEED    (0)
#define TTSATTR_MAXSPEED    (0xffffffff)
#define TTSATTR_MINVOLUME   (0)
#define TTSATTR_MAXVOLUME   (0xffffffff)

#define IANSRSN_NODATA      (0)
#define IANSRSN_PRIORITY    (1)
#define IANSRSN_INACTIVE    (2)
#define IANSRSN_EOF         (3)

typedef struct {
    BYTE bMouthHeight;
    BYTE bMouthWidth;
    BYTE bMouthUpturn;
    BYTE bJawOpen;
    BYTE bTeethUpperVisible;
    BYTE bTeethLowerVisible;
    BYTE bTonguePosn;
    BYTE bLipTension;
} TTSMOUTH, *PTTSMOUTH;

// --- GUIDs -----------------------------------------------------------------
// Using __declspec(selectany) so the header can be included in several TUs.
#define S4_GUID(name, l, w1, w2, b1, b2, b3, b4, b5, b6, b7, b8) \
    extern "C" __declspec(selectany) const GUID name = { l, w1, w2, { b1, b2, b3, b4, b5, b6, b7, b8 } }

S4_GUID(CLSID_TTSEnumerator,  0xD67C0280, 0xC743, 0x11cd, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);
S4_GUID(CLSID_MMAudioDest,    0xCB96B400, 0xC743, 0x11cd, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);
S4_GUID(CLSID_AudioDestFile,  0xD4623720, 0xE4B9, 0x11cf, 0x8D, 0x56, 0x00, 0xA0, 0xC9, 0x03, 0x4A, 0x7E);
S4_GUID(CLSID_MSTTSEngine,    0xE0725551, 0x286F, 0x11d0, 0x8E, 0x73, 0x00, 0xA0, 0xC9, 0x08, 0x33, 0x63);

S4_GUID(IID_ITTSEnumW,        0x6B837B20, 0x4A47, 0x101B, 0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSFindW,        0x7AA42960, 0x4A47, 0x101B, 0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSCentralW,     0x28016060, 0x4A47, 0x101B, 0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSAttributesW,  0x1287A280, 0x4A47, 0x101B, 0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSDialogsW,     0x47F59D00, 0x4A47, 0x101B, 0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSNotifySinkW,  0xC0FA8F40, 0x4A46, 0x101B, 0x93, 0x1A, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSNotifySink2W, 0x599F77E1, 0xE42E, 0x11d1, 0xBE, 0xD8, 0x00, 0x60, 0x08, 0x31, 0x7C, 0xE8);
S4_GUID(IID_ITTSBufNotifySink,0xE4963D40, 0xC743, 0x11cd, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);
S4_GUID(IID_ILexPronounceW,   0x090CD9A2, 0xDA1A, 0x11CD, 0xB3, 0xCA, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ILexPronounce2W,  0xD6E56341, 0xB3EA, 0x11d1, 0xAF, 0xA5, 0x00, 0x00, 0xF8, 0x1E, 0x88, 0x0D);
S4_GUID(IID_IAttributesW,     0x1D59DED1, 0xE367, 0x11d1, 0xBE, 0xD7, 0x00, 0x60, 0x08, 0x31, 0x7C, 0xE8);
S4_GUID(IID_ISpchErrorW,      0x9B445335, 0xE39F, 0x11d1, 0xBE, 0xD7, 0x00, 0x60, 0x08, 0x31, 0x7C, 0xE8);

S4_GUID(IID_IAudio,               0xF546B340, 0xC743, 0x11cd, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);
S4_GUID(IID_IAudioDest,           0x2EC34DA0, 0xC743, 0x11cd, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);
S4_GUID(IID_IAudioDestNotifySink, 0xACB08C00, 0xC743, 0x11cd, 0x80, 0xE5, 0x00, 0xAA, 0x00, 0x3E, 0x4B, 0x50);
S4_GUID(IID_IAudioFile,           0xFD7C2320, 0x3D6D, 0x11b9, 0xC0, 0x00, 0xFE, 0xD6, 0xCB, 0xA3, 0xB1, 0xA9);
S4_GUID(IID_IAudioFileNotifySink, 0x492FE490, 0x51E7, 0x11b9, 0xC0, 0x00, 0xFE, 0xD6, 0xCB, 0xA3, 0xB1, 0xA9);

// --- Interfaces ------------------------------------------------------------
struct ITTSCentralW;
typedef ITTSCentralW *PITTSCENTRALW;

struct ITTSEnumW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Next(ULONG celt, PTTSMODEINFOW rgelt, ULONG *pceltFetched) = 0;
    virtual HRESULT STDMETHODCALLTYPE Skip(ULONG celt) = 0;
    virtual HRESULT STDMETHODCALLTYPE Reset(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE Clone(ITTSEnumW **ppenum) = 0;
    virtual HRESULT STDMETHODCALLTYPE Select(GUID gModeID, PITTSCENTRALW *ppiTTSCentral, LPUNKNOWN pIUnknownForAudio) = 0;
};

struct ITTSFindW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Find(PTTSMODEINFOW pTTSFind, PTTSMODEINFORANK pRank, PTTSMODEINFOW pModeInfo) = 0;
    virtual HRESULT STDMETHODCALLTYPE Select(GUID gModeID, PITTSCENTRALW *ppiTTSCentral, LPUNKNOWN pIUnknownForAudio) = 0;
};

struct ITTSCentralW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Inject(LPCWSTR pszTag) = 0;
    virtual HRESULT STDMETHODCALLTYPE ModeGet(PTTSMODEINFOW pttsInfo) = 0;
    virtual HRESULT STDMETHODCALLTYPE Phoneme(VOICECHARSET eCharacterSet, DWORD dwFlags, SDATA dText, PSDATA pdPhoneme) = 0;
    virtual HRESULT STDMETHODCALLTYPE PosnGet(PQWORD pqwTimeStamp) = 0;
    virtual HRESULT STDMETHODCALLTYPE TextData(VOICECHARSET eCharacterSet, DWORD dwFlags, SDATA dText, PVOID pNotifyInterface, IID IIDNotifyInterface) = 0;
    virtual HRESULT STDMETHODCALLTYPE ToFileTime(PQWORD pqTimeStamp, FILETIME *pFT) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioPause(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioResume(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioReset(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE Register(PVOID pNotifyInterface, IID IIDNotifyInterface, DWORD *pdwKey) = 0;
    virtual HRESULT STDMETHODCALLTYPE UnRegister(DWORD dwKey) = 0;
};

struct ITTSAttributesW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE PitchGet(WORD *pwPitch) = 0;
    virtual HRESULT STDMETHODCALLTYPE PitchSet(WORD wPitch) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeGet(DWORD *pdwRealTime) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeSet(DWORD dwRealTime) = 0;
    virtual HRESULT STDMETHODCALLTYPE SpeedGet(DWORD *pdwSpeed) = 0;
    virtual HRESULT STDMETHODCALLTYPE SpeedSet(DWORD dwSpeed) = 0;
    virtual HRESULT STDMETHODCALLTYPE VolumeGet(DWORD *pdwVolume) = 0;
    virtual HRESULT STDMETHODCALLTYPE VolumeSet(DWORD dwVolume) = 0;
};

struct ITTSNotifySinkW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE AttribChanged(DWORD dwAttribute) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioStart(QWORD qTimeStamp) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioStop(QWORD qTimeStamp) = 0;
    virtual HRESULT STDMETHODCALLTYPE Visual(QWORD qTimeStamp, WCHAR cIPAPhoneme, WCHAR cEnginePhoneme, DWORD dwHints, PTTSMOUTH pTTSMouth) = 0;
};

struct ITTSNotifySink2W : public ITTSNotifySinkW {
    virtual HRESULT STDMETHODCALLTYPE Error(LPUNKNOWN pError) = 0;
    virtual HRESULT STDMETHODCALLTYPE Warning(LPUNKNOWN pWarning) = 0;
    virtual HRESULT STDMETHODCALLTYPE VisualFuture(DWORD dwMilliseconds, QWORD qTimeStamp, WCHAR cIPAPhoneme, WCHAR cEnginePhoneme, DWORD dwHints, PTTSMOUTH pTTSMouth) = 0;
};

struct ITTSBufNotifySink : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE TextDataDone(QWORD qTimeStamp, DWORD dwFlags) = 0;
    virtual HRESULT STDMETHODCALLTYPE TextDataStarted(QWORD qTimeStamp) = 0;
    virtual HRESULT STDMETHODCALLTYPE BookMark(QWORD qTimeStamp, DWORD dwMarkNum) = 0;
    virtual HRESULT STDMETHODCALLTYPE WordPosition(QWORD qTimeStamp, DWORD dwByteOffset) = 0;
};

struct IAudio : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Flush(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE LevelGet(DWORD *pdwLevel) = 0;
    virtual HRESULT STDMETHODCALLTYPE LevelSet(DWORD dwLevel) = 0;
    virtual HRESULT STDMETHODCALLTYPE PassNotify(PVOID pNotifyInterface, IID IIDNotifyInterface) = 0;
    virtual HRESULT STDMETHODCALLTYPE PosnGet(PQWORD pqwPosn) = 0;
    virtual HRESULT STDMETHODCALLTYPE Claim(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE UnClaim(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE Start(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE Stop(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE TotalGet(PQWORD pqwTotal) = 0;
    virtual HRESULT STDMETHODCALLTYPE ToFileTime(PQWORD pqWord, FILETIME *pFT) = 0;
    virtual HRESULT STDMETHODCALLTYPE WaveFormatGet(PSDATA pdWFEX) = 0;
    virtual HRESULT STDMETHODCALLTYPE WaveFormatSet(SDATA dWFEX) = 0;
};

struct IAudioDest : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE FreeSpace(DWORD *pdwBytes, BOOL *pfEOF) = 0;
    virtual HRESULT STDMETHODCALLTYPE DataSet(PVOID pBuffer, DWORD dwSize) = 0;
    virtual HRESULT STDMETHODCALLTYPE BookMark(DWORD dwMarkID) = 0;
};

struct IAudioDestNotifySink : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE AudioStop(WORD wReason) = 0;
    virtual HRESULT STDMETHODCALLTYPE AudioStart(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE FreeSpace(DWORD dwBytes, BOOL fEOF) = 0;
    virtual HRESULT STDMETHODCALLTYPE BookMark(DWORD dwMarkID, BOOL fFlushed) = 0;
};

struct IAudioFileNotifySink;
struct IAudioFile : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Register(IAudioFileNotifySink *pNotify) = 0;
    virtual HRESULT STDMETHODCALLTYPE Set(LPCWSTR pszFile, DWORD dwFlags) = 0;
    virtual HRESULT STDMETHODCALLTYPE Add(LPCWSTR pszFile, DWORD dwFlags) = 0;
    virtual HRESULT STDMETHODCALLTYPE Flush(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeSet(WORD wRealTime) = 0;
    virtual HRESULT STDMETHODCALLTYPE RealTimeGet(WORD *pwRealTime) = 0;
};

struct IAudioFileNotifySink : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE FileBegin(DWORD dwID) = 0;
    virtual HRESULT STDMETHODCALLTYPE FileEnd(DWORD dwID) = 0;
    virtual HRESULT STDMETHODCALLTYPE QueueEmpty(void) = 0;
    virtual HRESULT STDMETHODCALLTYPE Posn(QWORD qwProcessed, QWORD qwLeft) = 0;
};

// --- Pronunciation lexicons (sapi4render 1.2, "lex" command) -----------------
// Vtable orders and argument counts verified against msttssyn.dll 4.0.4.2512:
// ILexPronounceW vtable 0x636a00b8 (Add 0x6367cdc9 "ret 0x1c" = 6 args, Get
// 0x6367ceec "ret 0x2c" = 10 args, Remove 0x6367cf3f), ILexPronounce2W vtable
// 0x636a0100 (11 entries). Get is GetFrom(dwLex = 0xFFFFFFFF, ...) in the MS engine.
typedef enum {
    VPS_UNKNOWN = 0, VPS_NOUN, VPS_VERB, VPS_ADVERB, VPS_ADJECTIVE, VPS_PROPERNOUN,
    VPS_PRONOUN, VPS_CONJUNCTION, VPS_CARDINAL, VPS_ORDINAL, VPS_DETERMINER,
    VPS_QUANTIFIER, VPS_PUNCTUATION, VPS_CONTRACTION, VPS_INTERJECTION,
    VPS_ABBREVIATION, VPS_PREPOSITION
} VOICEPARTOFSPEECH;

// ILexPronounce error codes (SAPI 4 numbering; 0x80040801 and 0x80040805 are the values
// msttssyn.dll returns for a bad word / a bad pronunciation, 0x636844ff / 0x6368451e).
#define LEXERR_INVALIDTEXTCHAR  ((HRESULT)0x80040801L)
#define LEXERR_INVALIDSENSE     ((HRESULT)0x80040802L)
#define LEXERR_NOTINLEX         ((HRESULT)0x80040803L)
#define LEXERR_OUTOFDISK        ((HRESULT)0x80040804L)
#define LEXERR_INVALIDPRONCHAR  ((HRESULT)0x80040805L)
#define LEXERR_ALREADYINLEX     ((HRESULT)0x80040806L)
#define LEXERR_PRNBUFTOOSMALL   ((HRESULT)0x80040807L)
#define LEXERR_ENGBUFTOOSMALL   ((HRESULT)0x80040808L)
#define LEXERR_INVALIDLEX       ((HRESULT)0x80040809L)

struct ILexPronounceW : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE Add(VOICECHARSET CharSet, LPCWSTR pszText, LPCWSTR pszPronounce,
                                          VOICEPARTOFSPEECH PartOfSpeech, PVOID pEngineInfo, DWORD dwEngineInfoSize) = 0;
    virtual HRESULT STDMETHODCALLTYPE Get(VOICECHARSET CharSet, LPCWSTR pszText, WORD wSense, LPWSTR pszPronounce,
                                          DWORD dwPronounceSize, DWORD *pdwPronounceNeeded, VOICEPARTOFSPEECH *pPartOfSpeech,
                                          PVOID pEngineInfo, DWORD dwEngineInfoSize, DWORD *pdwEngineInfoNeeded) = 0;
    virtual HRESULT STDMETHODCALLTYPE Remove(LPCWSTR pszText, WORD wSense) = 0;
};

struct ILexPronounce2W : public ILexPronounceW {
    virtual HRESULT STDMETHODCALLTYPE AddTo(DWORD dwLex, VOICECHARSET CharSet, LPCWSTR pszText, LPCWSTR pszPronounce,
                                            VOICEPARTOFSPEECH PartOfSpeech, PVOID pEngineInfo, DWORD dwEngineInfoSize) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetFrom(DWORD dwLex, VOICECHARSET CharSet, LPCWSTR pszText, WORD wSense,
                                              LPWSTR pszPronounce, DWORD dwPronounceSize, DWORD *pdwPronounceNeeded,
                                              VOICEPARTOFSPEECH *pPartOfSpeech, PVOID pEngineInfo, DWORD dwEngineInfoSize,
                                              DWORD *pdwEngineInfoNeeded) = 0;
    virtual HRESULT STDMETHODCALLTYPE RemoveFrom(DWORD dwLex, LPCWSTR pszText, WORD wSense) = 0;
    virtual HRESULT STDMETHODCALLTYPE QueryLexicons(BOOL fEngine, DWORD *pdwLex) = 0;
    virtual HRESULT STDMETHODCALLTYPE ChangeSpelling(DWORD dwLex, LPCWSTR pszReplace, LPCWSTR pszWith) = 0;
};
