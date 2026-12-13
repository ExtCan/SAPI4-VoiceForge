// wshook.h - the phones of the Microsoft engine's utterances, live, for Fantasia X's Wave Synth modes.
//
// A Wave Synth mode (a "wavesynth" chain, fxchain.h) speaks each utterance of its reader (Microsoft Sam,
// Mary or Mike) with the Wave Synth instead of the reader's voice. It needs the reader's phones with their
// timing and pitch: msttssyn.dll's synthesis segments (the 0x50-byte S records of wsdsp.h), which the
// engine keeps to itself. A detour on BackEnd::Segment (msttssyn.dll 4.0.4.2512, 0x63681cb2; the same
// routine sapi4render --dump-segments reads, docs/formats/sapi4.md) copies every record and the number of
// samples it became, then runs the engine's own code unchanged: the reader's PCM and timing stay exactly as
// they were, for every program in the process that uses the engine.
//
// The records go into one queue per engine object (BackEnd). At the end of each utterance (UnClaim) the
// audio proxy takes the run of records in its engine's queue whose sample counts add up to the utterance's
// PCM length, exactly (msttssyn writes every segment's samples and nothing else, so the sum is the length;
// sapi4render reports it as "consistent"), and whose phone boundaries carry every audio bookmark the engine
// placed in the utterance (it places them between segments: each phone, word and \Mrk\ tag). The sum
// alone is not enough: after a stop (AudioReset) the engine finishes making the stopped line in the
// background, and a run from that line's end into the next line's records can add up to the next line's
// length (sentences end with the same pauses). Which queue belongs to which proxy is learned on its first
// utterance and checked on every one after; records left before the run taken are dropped; a line whose
// phones are not found is spoken with the reader's own voice and logged.
//
// The code is patched in memory only, never on disk, and only when a Wave Synth mode is selected. Records
// are kept only while a Wave Synth mode is alive, with a cap per queue.
#pragma once
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <string>
#include <vector>

#define WSHOOK_RECORD_BYTES 0x50

// Installs the detour on that msttssyn.dll (once per process; true again on later calls for the same
// module). False + why when the module is not msttssyn.dll 4.0.4.2512 or its code is not the expected
// code (another program patched it): the engine is then left alone.
bool WsHookInstall(HMODULE msttssyn, std::string &why);

// A Wave Synth audio proxy starts (records are kept while at least one exists) / ends (its queue is
// forgotten).
void WsHookOpen(const void *owner);
void WsHookClose(const void *owner);

// The records of the utterance `owner` just received: n samples of PCM, with audio bookmarks at the sample
// positions `marks` (from its first sample; any order). True with the records (count * 0x50 bytes) and their
// sample counts (adding up to n; none when n is 0); false + why when no queue holds such a run. Takes them
// out of the queue, with any older records left before them.
bool WsHookTake(const void *owner, long long n, const std::vector<long long> &marks, std::vector<unsigned char> &recs,
                std::vector<int> &nout, std::string &why);

// The engine dropped its queued speech (IAudio::Flush after AudioReset): forget the records of owner's queue.
void WsHookFlush(const void *owner);
