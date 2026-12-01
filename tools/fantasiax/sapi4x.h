// sapi4x.h - Fantasia X additions to the reconstructed SAPI 4 header (tools/sapi4render/sapi4.h).
//
// sapi4.h is the verified reference (vtable orders and layouts checked on the live engines,
// notes/sapi4-oracle.md section 1). Fantasia X only adds what a *wrapper engine* needs:
//
//   * the GUIDs it owns (CLSID_FantasiaX) and the engine CLSIDs it loads,
//   * the IIDs of the secondary engine interfaces it forwards without interpreting them
//     (ITTSDialogsW, ILexPronounceW, ILexPronounce2W, IAttributesW: forwarded through
//     generic stdcall thunks, so their method lists do not have to be reconstructed here).
//
// Everything is in namespace-free extern "C" selectany GUIDs, like sapi4.h, so both headers can be
// included in several translation units.
#pragma once
#include "../sapi4render/sapi4.h"

// Fantasia X's own engine CLSID (fresh, uuid4 generated 2026-12-01). It is also the gEngineID of
// every Fantasia X mode. ARCHITECTURE.md section 11.
S4_GUID(CLSID_FantasiaX,        0x813483B3, 0x15BB, 0x4B55, 0x88, 0x75, 0xEC, 0x61, 0xC5, 0xBB, 0xED, 0x83);

// Base engines (HKCR\WOW6432Node\CLSID, notes/sapi4-oracle.md section 1.1).
S4_GUID(CLSID_TruVoiceEngine,   0xCA141FD0, 0xAC7F, 0x11D1, 0x97, 0xA3, 0x00, 0x60, 0x08, 0x27, 0x30, 0xFF);
S4_GUID(CLSID_TTS3000Engine,    0x5FB67320, 0xBF4B, 0x11D1, 0xAF, 0x19, 0x44, 0x45, 0x53, 0x54, 0x00, 0x00);

// ANSI variants (names from HKCR\WOW6432Node\Interface). MS Agent 2.0 (AgentSvr.exe 0x41552f)
// asks the central for ITTSAttributesA and gives up on the voice when that fails, so Fantasia X
// must forward it. A and W attribute interfaces have the same slots (no string arguments).
S4_GUID(IID_ITTSAttributesA,    0x0FD6E2A1, 0xE77D, 0x11CD, 0xB3, 0xCA, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSCentralA,       0x05EB6C6A, 0xDBAB, 0x11CD, 0xB3, 0xCA, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ITTSDialogsA,       0x05EB6C6B, 0xDBAB, 0x11CD, 0xB3, 0xCA, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);
S4_GUID(IID_ILexPronounceA,     0x2F26B9C0, 0xDB31, 0x11CD, 0xB3, 0xCA, 0x00, 0xAA, 0x00, 0x47, 0xBA, 0x4F);

// The IAudioDestNotifySink "reason" a real destination passes to AudioStop when it ran dry.
#ifndef IANSRSN_NODATA
#define IANSRSN_NODATA 0
#endif

// speech.dll's AudioDestFile returns this from WaveFormatGet before a format is set
// (notes/sapi4-oracle.md section 1.3); L&H TTS3000 relies on it.
#define FX_AUDERR_NEEDWAVEFORMAT ((HRESULT)0x80040302)
