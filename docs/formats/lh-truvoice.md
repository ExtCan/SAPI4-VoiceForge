# L&H TTS3000 voice fonts: `<Lang>vm160.dll` / `<Lang>vf160.dll`

This is the curated format reference for `voiceforge.lh`. It replaces `Decompiled/notes/lh-truvoice.md`
and corrects that research note where later work found it wrong. The corrections are marked
**(corrected)**.

**Addresses.** Unless another DLL is named, addresses are virtual addresses in **Engvm160.dll**: image
base 0x63500000, the unoptimised "debug" build. **Dunvm160.dll** (base 0x63200000) is the reference for
the /O2 "opt" build that every other language uses.

**Tags.**

| tag | meaning |
|---|---|
| [C] | confirmed by disassembly *and* by working code or engine ground truth |
| [D] | confirmed by disassembly only |
| [H] | hypothesis |

**Code.**

| file | role |
|---|---|
| `voiceforge/lh/voicefont.py` | locator, codec, segment model, writer |
| `voiceforge/lh/pe.py` | PE rebuild |
| `voiceforge/lh/transform.py` | edits |
| `voiceforge/lh/synth.py` | preview synthesiser and analysis |
| `voiceforge/lh/design.py`, `presets.py` | one-call voice design for preset 1, character presets (§14) |
| `voiceforge/lh/runtime.py` | the pack's TTS3000 language runtimes, virtual registry (§13) |
| `voiceforge/lh/backend.py` | the `'tts3000'` backend of `voiceforge.character` |
| `tools/vfharness` | ground-truth renderer (phone strings) |
| `tools/lhtext` | ground-truth renderer (text), no SAPI / registry / installation (§13) |
| `voiceforge/engines/lhharness.py` | Python wrapper for both tools |

## 0. Summary

* **What a voice DLL is.** A self-contained back end with:
  * prosody rules (durations, F0);
  * unit selection through a diphone matrix and polyphone tables;
  * a compressed **LPC-12 segment database**;
  * an LPC **lattice synthesiser** driven by a parametric glottal source.

  The DLL stores no waveforms. [C]
* **Sampling.** Native rate 11025 Hz, 16-bit mono. One "tic" is 11 samples. An unstretched frame is 44
  samples (4 ms). [C]
* **Segment database.** Every segment is a bit stream of frames. A frame holds:
  * 12 reflection coefficients in Q7;
  * an excitation-RMS index;
  * a breathiness value `p4`;
  * a voicing value.

  `voiceforge.lh` decodes all **26,711 segments of the 18 DLLs** and re-encodes them to the identical
  words. [C, `tests/test_lh_voicefont.py`]
* **A rebuilt database is invisible to the engine.** `VoiceFont.save()` re-encodes every segment and
  re-packs the whole DB into a new PE section. The original DLL code then renders **bit-identical PCM**,
  also when the image is relocated and also through SAPI 4. This holds for 10 voices covering all 9
  languages in the tests, and for all 18 voices in the development runs (§9). [C]
* **Codec variants.** There are two: **'q'**, with de-quantiser tables and a per-frame update bit, and
  **'raw8'**, with 8-bit k values and no update bit (§3.3, §11). [C]
* **Speakers.** `vfSetSpkr(1..9)` selects a preset of {rate offset, pitch offset}. The English build
  adds 9 voice-quality floats per preset. `vfTuneSpkr` sets speed and pitch steps, and `vfGetCaps(98)`
  selects one of 8 effects. [C]

## 1. Files, registry, call chain

A language pack `lhtts<lng>` installs:

| file | role |
|---|---|
| `Lhsp\Voice\<LNG>vm160.dll` / `<LNG>vf160.dll` | the voice |
| `Lhsp\Language\<LNG>CT160.dll` | the language core (`TtsEg*` API) |
| `Lhsp\G2P\<LNG>g2p60.dll` | grapheme-to-phoneme rules |
| `Lhsp\TPP\*` | text pre-processing |
| `Lhsp\System\ttsmgr32.dll` | the TTS manager |
| `LHSAPI30.DLL` | the SAPI 4 engine {5FB67320-BF4B-11d1-AF19-444553540000} |

`DllRegisterServer` writes the following (Engvm160 table 0x63590258) [C]:

```
HKLM\SOFTWARE\L&H\TTS\V6.0\Voice\ENG_GB   Peter = {227A0E41-A92A-11d1-B17B-0020AFED142E}
HKCR\CLSID\{227A0E41-...}\MiscInfo  Name=<WinDir>\LHSP\Voice\ENGVM160.DLL  Voice Type=Male  Age=Adult
                                      Data File=None  Version=V6.00
```

The call chain:

1. ttsmgr32 calls `LoadLibrary` on the path in `MiscInfo\Name` and fetches the vf* exports **by
   ordinal**.
2. It passes a 15-dword function table to the core (ENGCT160 `TtsEgCheckDct`, command 0x29a). [D]

**Voice path limit (new) [C]:** the TTS3000 stack accepts a voice-DLL path of at most **79 characters**
(an 80-byte buffer). With a longer path the voice silently disappears from enumeration. In our tests
SAPI 4 then lists 46-50 modes instead of 51. `lhharness.render_text` serves long paths from a short
temporary copy.

**Voice load failures fall back silently (new) [C]:** the manager loads every voice DLL of the language
(ENGVF160 first) with `LoadLibraryA`. When the DLL named for the requested CLSID does not load (error 193
for a truncated or malformed image, 126 for a wrong path), the manager speaks with another voice of the
language, and sapi4render still exits 0. `render_text` therefore checks the DLL with `vfharness info`
first and runs sapi4render with `--apitrace`; it fails unless the trace shows `LoadLibraryA(<our path>)`
with a non-zero module. `sapi4render --lh-voice-dll` serves the path as UTF-8 while the manager reads it
as ANSI, so only an **ASCII** path reaches the right file (`café\x.dll` failed with error 126). Other
paths are served from an ASCII copy in TEMP.

## 2. Exported API (`__stdcall`, fetched by ordinal) [C = exercised by vfharness]

| ord | name | signature | semantics |
|---|---|---|---|
| 8 | vfOpen | `int (void)` | allocates an instance (0xaef8 bytes), returns handle 1..64. Defaults: spk 1, tune 5/5, sil 2, vol 8. [C] |
| 1 | vfClose | `int (int h)` | [C] |
| 9 | vfP2Tic | `int (int h, P2IN*, P2OUT*)` | prosody + unit selection, state -> 3. [C] |
| 2 | vfGenPcm | `int (int h, short *buf, int max, int *got)` | `*got` = 0 when finished. [C] |
| 13 | vfSetSynthRange | `int (int h, unsigned start, unsigned end)` | only in state 3; samples rounded down to tics. |
| 10 | vfSetSegDb | `int (int h, void*)` | stub, returns 0. The DB is static. [D] |
| 12 / 15 / 5 | vfSetSpkr / vfTuneSpkr / vfGetSpkr | | speaker 1..9 (vfSetSpkr also resets the tune to 5/5); speed a and pitch b in 1..9. [C] |
| 14 / 7 / 11 / 4 | vfSetVol / vfGetVol / vfSetSil / vfGetSil | | volume 0..9 (VOL table); trailing silence v*200 tics. [C] |
| 3 | vfGetCaps | `int (WORD code, void *p)` | code 2: `*(WORD*)p = 11` (11 kHz). 97: loud flag. 98: voice effect 0..7. 99: flag. [C] |
| 6 | vfGetVersion | | 2, 0, 20000, "vf60.c". [C] |
| 99 | TtsEgGetCodeInfo | `void (char out[33])` | 32-byte licence block (Engvm160: `251f2539...393f2056`). **A replacement voice must return the same block.** `save()` never touches it. [C] |
| 97 / 98 | DllRegisterServer / DllUnregisterServer | | registry, §1. vfharness never calls them. |

### 2.1 vfP2Tic structures [C]

```c
typedef struct { int first, last; BYTE *a1, *a2, *a3, *a4, *a5; } P2IN;   // each aK -> element [first]
                                                  // Jpj: + BYTE *a6, *a7 (see below)
typedef struct { struct MARK *markers; int unk[4]; BYTE *phones /* inst+0x505 */; BYTE *a1;
                 short *dur /* tics, [i] */; int first, last, cap /* 0x500 */; unsigned total /* tics */; } P2OUT;
```

The tracks:

| track | content |
|---|---|
| a1 | number of embedded markers before each phone |
| a2 | phone/prosody symbols |
| a4 | intonation labels (`A` = accent) |
| a3, a5 | rule annotations; `~` = unset |

Phone-string normalisation:

* a leading or trailing `\x11 /` pair is dropped;
* `'` and `"` are stress marks;
* a space becomes `-` (word boundary);
* `.` becomes `#` (pause).

**Japanese tracks (new) [C]:** the Japanese voices read two more track pointers, a6 at P2IN+0x1c and a7 at
P2IN+0x20, and copy them to instance +0x4123 / +0x4600 (Jpjvm160 sub at rva 0xc8a0). a7 carries
intonation labels: `A` changes the output, blank (0) and `~` do not; a6 had no audible effect in the
tests. A caller that passes the 5-track struct hands the voice whatever follows on the stack. Old
vfharness builds did that, so their Japanese renders depended on stack contents (4 of 14 random strings
differed from a defined input). vfharness now passes a6/a7 (blank by default, `--a6/--a7`).

**Input limits (new) [C]:**

* The instance arrays hold 0x500 entries, and the normalised string can be up to twice the input:
  Ged turns 600 bytes of `ab ab ...` into 1198 entries, and Eng `a#a#...` grows ×1.5. Plain strings of
  about 1274 phones and more overrun the arrays: access violation in 14 of the 18 voices.
* Kok also keeps about 320 word or pause groups. 650 bytes of `a a a ...` corrupt its heap
  (STATUS_HEAP_CORRUPTION 0xc0000374, which ends the process past any exception handler).
* vfharness and `lhharness` accept at most **512** phone bytes per utterance. Random 600-byte strings
  stayed below 830 entries in every voice.

**Bytes outside the alphabet (new) [C]:** some bytes that are not phones of the voice crash vfP2Tic, for
example 0x04 in Dun (a write to 0xfffd5c1c) and 0xc6 in Eng. All 255 bytes were tried in the `#ma?ma#`
frame on all 18 voices:

* 9-15 bytes per voice crash;
* 1-3 bytes per voice corrupt the heap;
* four voices have one endless loop each: Ged on 0x0b, Iti on 0xb4, Kok and Spe on 0x0c.

All of these bytes are control bytes (TAB, LF and CR among them) or bytes >= 0x80, and none is a phone
code of the voice (the byte-to-class map of §4).
Printable ASCII that is not a phone is ignored or handled as a symbol (`:` in English, for example).
`lhharness.check_phones` therefore accepts the phone codes plus printable ASCII and rejects everything else
before the DLL sees it. vfharness catches any remaining access violation and reports it.

### 2.2 Instance layout **(corrected)**

The research note gave the debug-build offsets and said the opt build differs only at 0x4628..0x4634.
That is not right.

* **The English (debug) build and the Spanish build** use the offsets below.
* **Dun, Frf, Ged, Iti, Kok and Rur** have *every* field from +0x4628 upwards 4 bytes lower. The code
  contains the displacements 0x914c / 0xa0ec instead of 0x9150 / 0xa0f0. vfharness detects this and
  reports `"dump_layout"`.
* **The Japanese build** uses neither layout, so it cannot be dumped.

The dumped segment ids equal the diphone-matrix lookup, and the dumped speaker pitch offset equals the
preset table, in all 8 dumpable languages. [C]

| off (debug) | meaning |
|---|---|
| 0x0004 + i, 0x0504 + i, ... | the a1..a5 tracks, BYTE[0x500] each |
| 0x190c + 2i | phone durations in tics |
| 0x4628 / 0x462a / 0x462c / 0x462e / 0x4630 | speaker / tuneA / tuneB / volume / silence |
| 0x464a + 6j | pitch targets {i16 p, u16 d (samples), i16 x} |
| 0x554a | speaker pitch offset |
| 0x554c + 4k | frame-timing groups {u16 end frame, u16 samples per frame} |
| 0x9150 / 0x9152 + 2i | number of timing groups / frames per phone |
| 0xa0f0 + 2i | selected segment id for phone i |
| 0xab04 / 0xab08 | state / total tics |

**Global state (new) [C]:** the voice keeps process-global state between utterances, for example the
excitation noise generator. Rendering the same input twice in one process gives different PCM. Every
vfharness job therefore loads its DLL fresh. Two different DLLs in one process do not interfere.

## 3. Segment database [C: bit-exact round trip of every segment of all 18 voices]

### 3.1 Index and chunks

* **SEG[id]**, id 1..N, is an array of `{u32 chunk_va, u32 word_offset}` (Engvm160 0x63589ff0,
  N = 2376). The code reference is 0x6350d51b, `mov edx,[ecx*8+T+4]; mov eax,[eax*8+T]; lea
  ecx,[eax+edx*4]`. The opt build uses the forms `mov ecx,[eax+T+4]; mov eax,[eax+T]`.
* A segment starts at `chunk_va + 4*word_offset`. `{0,0}` means the segment is absent.
* `chunk_va` is an **absolute VA** and carries a HIGHLOW base relocation for every present entry.
  Absent entries have none. [C: all 18 DLLs]
* **SEG[0] is not part of the index (new):**
  * it overlaps neighbouring data: the tail of the RMS table in Engvm160, and the last two DQ_PTR
    entries, with their relocations, in Frfvm/vf160;
  * a writer must never touch entry 0 or its relocations.
* **Chunks:**
  * at most 16384 words (64 KB) each, with word offsets below 16384;
  * segments in id order and contiguous;
  * Engvm160 has 7 chunks, in .data/.rdata;
  * Itivm160 and Rurvm160 fill a chunk to exactly 16384 words.
* **FC[id]** (u8) gives the number of frames; 0 means absent. It sits at Engvm160 0x63510087 + id and is
  read by the single instruction `movzx r16, byte [r32 + FC]` in every build:

  | DLL | address | instruction bytes |
  |---|---|---|
  | Engvm160 | 0x63501989 | `66 0f b6 91 87005163` |
  | Dunvf160 | 0x631015f7 | |
  | Jpjvm160 | 0x64a616ae | |

  That instruction is the reliable locator **(new)**. The research tool searched structurally for the
  zero pattern of SEG, which is ambiguous for voices without absent segments (Jpj).
* A segment's length in words is `floor(nbits/32) + 1`. An all-zero word follows when nbits is a
  multiple of 32. Unused tail bits are 0.

### 3.2 Bit reader (sub_6350d5ec; opt 0x6320840e)

MSB-first inside little-endian u32 words. `get(n)`, for n <= 16, returns the next n bits unsigned.

### 3.3 Codec tables

| name | Engvm160 | content |
|---|---|---|
| HDRBITS[12] | 0x63585de4 | `2 2 2 2 1 1 1 1 1 2 0 0`: mode-field width per parameter group |
| FULLBITS[12] | 0x63585df0 | `8 12 12 12 9 10 10 1 1 12 0 0`: [0] raw-k width, [2] RMS, [4] p4, [7] voicing |
| ENABLED[12] | 0x63585dfc | `1 0 1 0 1 0 0 1 0 0 0 0`: coded groups 0 (k), 2 (RMS), 4 (p4), 7 (voicing) |
| CB[12] | 0x63585e08 | key widths for k1..k12 ('q' only) |
| DQ_PTR[12] | 0x63589db0 | 12 de-quantisers, 2^CB[i] signed bytes each (k*128, monotone) |
| RMS[] | see below | u16, ~3 % (0.26 dB) per step, starting with a run of zeros |
| PT[357] | 0x63587014 | pitch periods, §5.2 |

The opt build stores HDRBITS/FULLBITS/ENABLED/CB at a 16-byte stride (Dunvm160 0x63210570/80/90/a0).

**'raw8' builds** (Ged-m, Jpj, Kok, Spe) read the coefficient keys with `movzx ax, byte [FULLBITS]`
(Gedvm160 0x640b854a). [C]

**RMS table (corrected):**

* **Location.** The research tool assumed the table follows DQ_PTR. That holds only for the debug
  build. In **Frfvm160/Frfvf160 it does not**: the tool read the SEG index as "RMS" there, so the
  research-era French RMS values and syntheses are wrong. The reliable reference is the `mov r16,
  [idx*2 + RMS]` right after the "RMSNa overflow" `fprintf`:

  | DLL | address | instruction |
  |---|---|---|
  | Engvm160 | 0x6350db2b | `mov ax,[edx*2+0x63589de0]` |
  | Gedvm160 | 0x640b877c | |

* **Limit.** `cmp idx, LIMIT; jb ok` precedes the message (Engvm160 0x6350db03 `cmp eax,0x10b`). An
  index at or above the limit only prints the message; the table is still read.
* **Usable range (new).** In most DLLs the last index below LIMIT already reads neighbouring data: 0,
  or a stray value such as 300 (Engvf160) or 2570 (Kokvf160). The usable table is therefore the
  monotone run (`Codec.rms_usable`). In all 18 voices the highest index any segment uses is exactly
  `rms_usable - 1`. Engvm160: limit 267, usable 266.

### 3.4 Segment layout (sub_6350d56c header, sub_6350da6b frames)

```
for i in 0..9 where ENABLED[i]:
    hdr[i] = get(HDRBITS[i])
    if i == 0 and hdr[0] == 0:
        base[k] = get(KB(k)) k=0..11      # 'q': KB=CB[k]; 'raw8': KB=FULLBITS[0]=8
        dbits[k] = get(4)    k=0..11
    elif i in (2,4,7):
        mode 0: base = get(FULLBITS[i]); dbits = get(4)
        mode 1: nb = get(4); mag = get(nb); sign = get(1); dbits = get(4)   # offset = sign ? -mag : mag
for f in 0..FC[id]-1:
    sil = get(1)
    group 0 (skipped if sil): upd = get(1) ['q' only; 'raw8': upd = 1]
        if upd and hdr[0]==0: code[k] = get(dbits[k]); 'q': k = DQ[k][(code + base) & 0xff]
                                                       'raw8': k = int8((code + base - 0x80) & 0xff)
        (k persists across frames, including silence frames, until the next update)
    groups 2,4,7 (silence: no bits, "last" reset):
        mode 0: val = base + get(dbits)
        mode 1: val = (last is none) ? get(FULLBITS[i]) : last + offset + get(dbits); last = val
    silence: voicing = RMS = 0; the p4 decoder value carries over
```

Header modes 2 and 3 are never used; the decoder rejects them. The synthesiser receives k[12] (Q7),
RMS = RMS[idx], p4, voicing and the silence flag. In 3-bit-voicing voices (the raw8 builds) voicing is
a level 0..7 [H: mixed excitation].

### 3.5 Writing segments [C]

* **The quantiser.** `quantise_segment()` works as follows:
  * a k value maps to the nearest de-quantiser entry ('q', never -128 = k -1.0) or to Q7 ('raw8');
  * per coefficient, `base = min(idx)` and `dbits = bitlen(max - min)`;
  * the update bit is cleared when the coefficients repeat;
  * each scalar group takes the cheaper of header modes 0 and 1.
* **Round trip.** `decode(encode(quantise(f)))` reproduces `f`. A DB re-quantised this way renders
  identically in the engine: **the engine depends only on the decoded parameters**, not on the header
  modes or the bit layout. [C]
* **Constraints:**
  * 1..255 frames;
  * |k| <= 127;
  * RMS index < `rms_usable`;
  * p4 < 2^FULLBITS[4];
  * voicing < 2^FULLBITS[7];
  * segment ids are fixed by the diphone matrix and polyphone tables (§4).

## 4. Units: phones, diphones, polyphones

* **Phone map and matrix.** The phone map PMAP[256] (u8: byte -> class 1..NPH) sits **directly before**
  the diphone matrix MAT[(NPH+1)^2] (u16) in every build. This is new: it locates the Frf/Jpj/Kok
  tables, which the research tool could not find.
* **Matrix lookup code.**

  | build | address | code |
  |---|---|---|
  | debug | 0x63509cab | `imul edx,edx,0x66; mov dx,[edx+ecx*2+MAT]` |
  | opt | Dunvm160 0x63206609 | `imul eax,eax,0x2f; add eax,ecx; mov ax,[eax*2+MAT]; and ah,0x9f` |
  | Frf/Kok/Jpj | Frfvm160 0x63d073b3 | lea/shl chains, then the common `mov ax,[r*2+MAT]; and ah,0x9f` |

* **NPH by voice.**

  | voices | NPH |
  |---|---|
  | Eng | 50 |
  | Dun | 46 |
  | Ged-m, Rur | 52 |
  | Ged-f | 43 |
  | Frf | 41 |
  | Kok | 39 |
  | Jpj | 37 |
  | Iti, Spe | 30 |

* **Matrix entries.** An entry & 0x9fff is the segment id. Bit 13 means polyphone candidates exist;
  bit 14 means across a word boundary.
* **Boundary diphones.** When the right phone follows a word boundary and 0 < id <= LIMIT, the id gets
  +OFFSET:

  | voice | LIMIT | OFFSET |
  |---|---|---|
  | Eng | 152 | 1891 |
  | Dun | 100 | 1359 |
  | Frf-m | 37 | 1115 |

* **Polyphones** (debug build) come from POLY_INDEX / LO / HI / STRTAB (Engvm160 0x635833d2,
  0x635843c8, 0x6358446c, 0x63584910). For example, 2376 = `s-t+rJ`. The opt-build polyphone tables
  are still not parsed, so polyphone segments there have no names.
* **Named segments** (present): Eng 2350/2353, Rur 1675/1734, Ged-m 1357/1372, Dun 1431/1603, Frf-m
  1124/1550, Kok 932/1427, Spe 774/1419, Iti 727/1215, Jpj 457/545.
* **Ground truth (harness dump).** `#'mama#` selects:

  | voice | segment ids |
  |---|---|
  | Eng | 168 545 1321 545 361 |
  | Frf-m | 49 291 17 291 137 |
  | Ged-m | 103 412 869 412 210 |

  All equal `VoiceFont.lookup_pair`.

## 5. Prosody inside the voice

### 5.1 Durations

```
dur = dur * (13 - (tuneA + RATE[spk])) / 8
```

* Values above 3000 are absolute.
* Effects 1 and 6 scale by AEE4/100.
* The edge frames of each phone keep `e = ((fast?28:32) * (13-tuneA-RATE)/8) * 11/8` samples.
* The middle frames share the rest.
* The total is the sum of the durations plus 200·sil tics.
* Measured: speaker rate -2 gives durations x10/8. [C]

### 5.2 Pitch

```
period = PT[clamp(p + 50, 50, 356) + 8*(tuneB - 5)]
```

* p is in table-index units (48 per octave) and already includes the speaker offset.
* `PT[i] ~= 453 * 2^(-i/48)`, so F0 ≈ 24.3·2^((p+50)/48) Hz.
* Unvoiced frames use a 55-sample "period".
* **(corrected)** PT has **357** entries, followed by 0, and is identical in all 18 voices.
* The excitation buffer holds 400 samples, so any period the engine uses must be ≤ 400.
* One tuneB step is 1/6 octave. The Japanese voices add another 4 indices per step in their intonation
  model, so a Japanese step is 1/4 octave (§13.4).

**Safe speaker pitch offsets (new) [C].** The stock presets lie between -95 and +24. With an edited
speaker-1 offset, tested on all 18 voices at tuneB 1, 5 and 9:

| offset | result |
|---|---|
| -112 | endless loop in 12 voices at tuneB 1 |
| -96 | access violation in Frf at tuneB 1 |
| -88 ... +64 | every voice renders, also with every phone accented (`A` in a4) |
| +72 | Jpj loses 7-8 dB at tuneB 9 |
| +96 ... +128 | periods of a few samples: -10..-25 dB at tuneB 9 |
| +200 | endless loop in Ged at tuneB 9 |

`VoiceFont.validate` therefore accepts an edited offset only in **-88..+64**
(`voicefont.SPEAKER_PITCH_RANGE`). A preset may keep its loaded value when that lies outside, as the
stock -90..-95 presets do. `transform.shift_pitch` accepts ±24 semitones; it stops a preset at the edge of
the range and never moves a stock preset further out.

### 5.3 Intonation labels

The table 0x63589c20 holds 25 records of 16 bytes: {u16 label, 7×i16}. Filling a4 with `A` adds an
accent peak. [C for 'A', H for the rest]

## 6. Synthesiser [D for the structure; `voiceforge.lh.synth` approximates it]

1. **Frame ring.** 16 entries, with smoothing of the k values through a 31-tap FIR in a transformed
   domain (sub_63502fe1). The excitation RMS is re-normalised to keep `RMS·√G`, where
   `G = 1/Π(1-k²)` (sub_635028cf).
2. **Excitation** (sub_6350a652):
   * silence: zero;
   * unvoiced: uniform noise with amplitude RMS·√3;
   * voiced: KLGLOTT88-like pulse `v(i) = a·i·(i - 2/3·Nopen)`, with OQ(N) between OQ_short and
     OQ_long, return-phase decay, inter-period smoothing `0.556·(v + 0.8·v_prev)`, breathiness
     `v·(1 + p4/256·P4SCALE·u)`, shimmer, flutter, and tilt `y = v - TILT·v[-1]`;
   * effect 5 (robot): impulses.
3. **Lattice** (sub_63501000):

   ```
   x = e·VOL[vol]
   for i = 12..1:
       x -= k_i·b_{i-1} >> 7
       b_i = b_{i-1} + k_i·x >> 7
   ```

   The equivalent direct form is A(z) = 1 + Σ a_j z^-j with the step-up `a_m^(m) = k_m`.
4. **Post filter.** De-emphasis `s = x + 217/256·s[-1]`, then a DC blocker, then `>>4`. Optional loud
   ×5. Clip at ±32000.
5. **VOL[10]** (Engvm160 0x635109d0): `0 8 17 26 34 52 72 101 144 205`.

## 7. Speaker model

* **Presets.** SPK[10] = {i16 rate, i16 pitch} (Engvm160 0x6357f504). Speaker 1 of Engvm160 is
  0/-48. Male voices are the female family shifted by about -40..-48 pitch units.
* **Voice quality (debug build only).** VQ[9] × 9 floats (0x63589a38): `return_decay, p4_scale,
  shimmer, oq_jitter, oq_long_period, oq_short_period, unused_18, unused_1c, tilt`. Measured effects on
  Engvm160 speaker 1 [C, `tests/test_lh_transform.py`]:

  | edit | effect |
  |---|---|
  | `tilt` 0.70 -> 0.95 | brighter: spectral centroid ×1.18, level ×0.62 |
  | `tilt` 0.70 -> 0.30 | darker and louder |
  | `p4_scale` 0.6 -> 3 | breathy: harmonicity ×0.85, 3-5.5 kHz band ×11 |

* **Effects.** `vfGetCaps(98)` effects 0..7: normal, calm, flat, whisper, monotone, robot, excited,
  wide.
* **TruVoice.** The "Adult Male #n" TruVoice presets belong to the separate TruVoice engine
  (tv_enua.dll), not to these DLLs.

## 8. PE image facts (new) [C]

* **Layout.** All 18 DLLs are PE32 with no certificate, no bound imports, no debug directory and no
  overlay. `.reloc` is the last section. File alignment is 0x1000 for Eng and 0x200 for the others.
  Every relocation is HIGHLOW.
* **Checksums.** The **stored checksums are stale**: the files were patched after linking, and Spe
  stores 0. `pe_checksum` equals `imagehlp!MapFileAndCheckSumA`. The loader ignores the field for DLLs.
* **Preferred bases.** Each voice has its own base (0x63100000 ... 0x654b0000). Both Spanish DLLs use
  0x10000000.

## 9. Rebuilding a voice DLL (`VoiceFont.save`) [C]

1. **Encode.** Every present segment is encoded. Unchanged segments use their exact codes; edited ones,
   or all of them with `requantize=True`, go through the quantiser.
2. **Pack.** Segments are packed in id order into chunks of at most 16384 words, each chunk aligned to
   16 bytes.
3. **New section.** The chunks go into a new section `.vfseg` (initialised data, read-only), placed at
   the RVA of the old `.reloc`. A rebuilt `.reloc` follows it. When the image was itself rebuilt
   before, its `.vfseg` is the last section before `.reloc`. That section is dropped, together with any
   relocation inside it, and the new database takes its place at the same RVA. A rebuilt DLL edited
   again therefore keeps its size: Engvm160 is 1040 KB in every generation, Kokvm160 1273 KB. Earlier
   builds appended a second `.vfseg`, so Engvm160 reached 1484 KB in the second generation.
4. **Index rewrite:**
   * `SEG[1..N] = {absolute chunk VA, word offset}`, absent entries `{0,0}`; SEG[0] is untouched;
   * FC[1..N] is rewritten;
   * by default the old segment words are zeroed, so nothing can still read them.
5. **Relocations.** Those of the old SEG chunk pointers are dropped, and one HIGHLOW per present
   segment is added. All other relocations are kept.
6. **Headers.** NumberOfSections, SizeOfImage and SizeOfInitializedData are updated, together with the
   relocation directory and a correct CheckSum.
7. **Tables.** Speaker, VQ, pitch and volume tables are patched in place when they were edited.
8. **Verification.** The new image is decoded again: exports, code_info, the present set, every frame
   and the tables must match.

**Results.** Engvm160 grows from 610 KB to 1.06 MB, because the old chunks stay in place, zeroed.

* **Through vfharness:**
  * all 18 voices render **bit-identically** to the originals: 4 phone strings each, with both
    verbatim and re-quantised DBs, relocated next to the loaded original, and with the preferred base
    reserved;
  * the tests run 10 voices, all 9 languages, including 4 raw8 voices.
* **Through SAPI 4** (`sapi4render --lh-voice-dll {CLSID}=rebuilt.dll`), the PCM is identical for:
  * Engvm160 and Engvf160 (English text);
  * Gedvm160 and Spevm160 (raw8, with English text through their language cores).
* **Edited segments.** A DLL with one edited segment renders differently from the original, but
  identically to the same edit stored re-quantised. The first unit, which was not edited, is sample
  identical.

## 10. Voice design (`voiceforge.lh.transform`), measured through the DLL [C]

Ratios are measured on the English male voice (Engvm160) unless the row names another voice.

| edit | measured |
|---|---|
| `formant_shift(1.2)` | formant ratio 1.19..1.21, level ×0.93..1.02 |
| `formant_shift(0.85)` | formant ratio 0.85..0.87 |
| `formant_shift(1.15)` on Gedvm160 (raw8) | ±0.04 (test) |
| speaker pitch +12 | F0 ×1.191 (2^(12/48) = 1.189) |
| speaker pitch +48 | F0 ×1.977 |
| speaker rate -2 | durations ×1.25 |
| `scale_pitch_table(1.3)` | F0 ×1.299 |
| `scale_pitch_table(0.8)` on Gedvm160 | F0 ×0.80 |
| `breathiness(0.6)` | harmonicity ×0.88, 3-5.5 kHz band ×8.8 |
| `gain(-6 dB)` | RMS ×0.494 |

The formant ratio is the median per-frame scale factor between the LPC envelopes of time-aligned
renders (`synth.formant_ratio`).

**Ranges (new) [C].** Validation enforces these ranges.

* `shift_pitch`: ±24 semitones, with presets limited as in §5.2.
* `gain`: **-24..+12 dB** (`transform.GAIN_DB_RANGE`). The edit moves each frame along the voice's RMS
  table, and that table covers only a limited range:

  | gain | frames pinned at the end of the table | measured level change |
  |---|---|---|
  | +12 dB | 8-40 % (depends on the voice) | Eng +11 dB |
  | +20 dB | 30-73 % | +15 dB |
  | +100 dB | all frames at the maximum | -6 dBFS and flat |
  | -24 dB | 9-44 % at the bottom | |
  | -40 dB | 54-91 % at the bottom | |

  Use the volume table for larger level changes.

**Formant method.** The specified route is reflection -> LPC -> LSF ×factor -> LPC -> reflection. It is
exact downwards. Upwards it must keep 12 LSFs below π, which builds a 20+ dB resonance in the 3-5.5 kHz
band (centroid ×1.63 at 1.2). The default for factors above 1 is therefore an envelope-resampling plus
Levinson refit (centroid ×1.11). Both are available through `method=`.

## 11. All voices

| DLL | name | build | codec | ids (present) | NPH | RMS limit/usable |
|---|---|---|---|---|---|---|
| Dunvf160 | Karen | opt | q | 1631 (1603) | 46 | 258/257 |
| Dunvm160 | Hans | opt | q | 1631 (1603) | 46 | 259/259 |
| Engvf160 | Carol | debug | q | 2376 (2353) | 50 | 265/264 |
| Engvm160 | Peter | debug | q | 2376 (2353) | 50 | 267/266 |
| Frfvf160 | Véronique | opt | q | 1582 (1558) | 41 | 267/267 |
| Frfvm160 | Pierre | opt | q | 1574 (1550) | 41 | 262/262 |
| Gedvf160 | Anna | opt | q | 1644 (1639) | 43 | 277/276 |
| Gedvm160 | Stefan | opt | raw8 | 1372 (1372) | 52 | 257/256 |
| Itivf160 | Barbara | opt | q | 1236 (1215) | 30 | 276/276 |
| Itivm160 | Stefano | opt | q | 1236 (1215) | 30 | 264/264 |
| Jpjvf160 | Naoko | opt | raw8 | 545 (545) | 37 | 264/264 |
| Jpjvm160 | Kenji | opt | raw8 | 545 (545) | 37 | 264/264 |
| Kokvf160 | Shin-Ah | opt | raw8 | 1431 (1427) | 39 | 266/265 |
| Kokvm160 | Jun-Ho | opt | raw8 | 1431 (1427) | 39 | 241/241 |
| Rurvf160 | Svetlana | opt | q | 1735 (1734) | 52 | 260/259 |
| Rurvm160 | Boris | opt | q | 1735 (1734) | 52 | 249/249 |
| Spevf160 | Carmen | opt | raw8 | 1434 (1419) | 30 | 273/272 |
| Spevm160 | Julio | opt | raw8 | 1434 (1419) | 30 | 255/254 |

## 12. Open questions

* **Rule semantics.** The a3/a5 annotations and the prosody rule tables (sub_63504052, 0x63590c48..).
* **Exact synthesis.** The exact FIR smoothing and the noise/flutter details needed for a bit-exact
  Python synthesiser. The current preview (`synth.resynthesize`) is approximate. Engvm160: envelope
  correlation 0.75-0.95, LSD 2.8-6.1 dB. Gedvm160/Frfvm160 are much worse, because their timing-group
  dump is not fully understood and the opt builds' p4 scaling is assumed.
* **Opt builds.** The opt-build polyphone tables, the Japanese instance layout, and the shifted-layout
  timing groups.
* **Text without SAPI: solved (§13).** `tools/lhtext` drives the pack's own TTS manager with a virtual
  registry, and the result is bit-identical to the installed engine. The SAPI route stays as a fallback
  (`lhharness.render_text(route='sapi')`).
* **Effects through SAPI.** LHSAPI30 replaces `\Chr=...\` tags with blanks for TTS3000 (traced), so the
  vfGetCaps(98) voice effects cannot be reached from MS Agent. The robot / monotone character uses the
  pitch-table remap instead (§14).
* **Tag timing.** In-text `\Pit=\`/`\Spd=\` tags become L&H inline commands (`ESC I n`, `ESC R n`). They
  select the same steps as the `ITTSAttributes` values, but the engine times the sentence differently:
  the renders differed in length by up to about 5 % (Japanese) and typically by less than 3 % (French,
  German, Korean) in the measurements (marker handling inside the voice; not analysed). Pitch and speed
  that must match a preview exactly belong in the `.acs` (manual topic 12, *Tags*).

## 13. Text route without SAPI or registry (`tools/lhtext`) [C]

### 13.1 Manager API (ttsmgr32.dll, `__stdcall`, by name)

The call sequence below was recorded on the installed engine, under sapi4render, with a debugger that
breaks on every ttsmgr32 / ENGCT160 / voice export (research tool `research/build_scripts/lh_character/spy/apispy.c`). It is the
sequence LHSAPI30 uses:

| call | arguments (traced values) | notes |
|---|---|---|
| `TtsInitialize(int *ch, int, void *sysinfo)` | (&ch, 0, out-struct) | `*ch` = 6000 + slot; sysinfo is filled ("TTS32 SDK 6.00" ...). The manager enumerates every core of the `Engines` key. |
| `TtsSetFreq(ch, code)` | 11 | 11 kHz, the voices' native rate (no resampling) |
| `TtsSelectEngine(ch, idx, 1)` | idx 1-based in `Engines` value order | loads core, G2P, TPP, user dictionary |
| `TtsSelectVoice(ch, idx)` | 1-based over the voice-name values of `Voice\<KEY>` (skipping `Language`) | loads the voice DLL from `HKCR\CLSID\{clsid}\MiscInfo\Name` |
| `TtsSetSpeechMode(ch, 1, vol, spk, speed, pitch, sil, x)` | (1, 9, -1, ...); -1 = unchanged | core `TtsEgSetMode` -> vfSetVol(vol), vfSetSpkr(spk), vfTuneSpkr(speed, pitch), vfSetSil(sil) |
| `TtsGetSpeechMode(ch, &vol, &spk, &speed, &pitch, &sil, &x)` | 9, 1, 5, 5, 2, 2 | |
| `TtsGenPcmBuf(ch, text, len, 0, cs, 1000, buf, &got, &flag)` | cs 1 = ANSI text (2 = Unicode, converted by `TtsConvString`) | first block; `got` is in bytes |
| `TtsGenNextPcmBuf(ch, 4000, buf, 0, &got, &flag)` | | until it returns **-100** (end) |
| `TtsUninitialize(ch)` | | |

Inside, the core calls `TtsEgGenPhonetic`, then `TtsEgProsodyHndl` (-> `vfGetCaps(99)`, `vfP2Tic`) once per
sentence, then `TtsEgGetPcmData` (-> `vfGenPcm`). The SAPI wrapper also builds and loads a user dictionary
(`TtsGenUsrDict` / `TtsLoadUsrDict`, files in `%WINDIR%\LHSP`). lhtext skips that step because it would write
to the Windows folder, and the dictionary is empty.

lhtext stops after `--max-seconds` of audio (default 600, at most 3600) and then reports `"truncated":true`.
`lhharness.render_text_direct` raises `EngineError` in that case. It returns the cut audio, with a logged
warning and `TextResult.truncated`, only when called with `allow_truncated=True`. `lhharness.text_route()`
tells callers which route (`direct` / `sapi`) `render_text` takes.

### 13.2 Registry the stack reads (served by the virtual registry)

All keys live under `HKLM\SOFTWARE\L&H`; the manager reads values with `RegEnumValueA` / `RegQueryInfoKeyA`.

```
TTS\V6.0\Engines            <Language>=<core dll>
TTS\V6.0\Voice\<KEY>        <voice name>={voice clsid} ...  Language=<Language>
TTS\V6.0\TPP\<KEY>          CTX_TEXT={clsid}  CTX_EMAIL={clsid}  Language=<Language>   (+ \PARSER Name=, Japanese)
G2P\<G2P KEY>\V3.00         Name=<g2p dll> Language= Original Language= Current Version=3.0 TTS Version=V6.00
                            (Russian: RUR_N; Korean/Russian also ENG_USA -> Enug2p60.dll; Japanese "V6.0")
TTS\V6.0\System             TTS Manager=  User Dictionary Engine=  UDCT Version=6.00
TTS\V6.0\TTS3000\Basic      Version=6.12      TTS\V6.0\TTS3000\<Language>  Version=6.11
HKCR\CLSID\{voice}\MiscInfo Name=<voice dll> Voice Type= Age= Data File= Version=
HKCR\CLSID\{tpp}\MiscInfo   Name=<txt60/eml60 dll> Description= Version= Command= Manufacturer=
```

The TPP DLLs are not loaded as COM objects: the stack does `LoadLibrary` on `MiscInfo\Name`. Every language
uses one CLSID family: voice female = base, male = base+1, CTX_TEXT = +2, CTX_EMAIL = +3
(`runtime.LanguageInfo.clsid`). Keys that are read but do not exist on an installed system either
(`TTS\Data`, `TTS\V6.0\Core`, `HKCU\SOFTWARE\L&H\TSO`, `...\DEBUG`) stay absent. Paths are limited to 79
ASCII characters (§1). `runtime.LanguageRuntime.staged()` copies a language folder to a short path when
needed.

### 13.3 Fidelity

The direct route was compared with the installed engine through sapi4render, as PCM sample for sample,
starting each render in a fresh process (the reference scripts are in `research/build_scripts/lh_character/fid`):

* **44 of 44 bit-identical:** all 9 languages, male and female, 1-3 sentences each, with numbers and
  punctuation. This includes Russian, Korean and Japanese text (Cyrillic, Hangul, Kana).
* **Settings:** speaker / speed / pitch steps set through `TtsSetSpeechMode` give exactly what SAPI
  `PitchSet`/`SpeedSet` give (the values an `.acs` stores), 6 of 6.
* **Tracks:** the dumped vfP2Tic tracks rendered through vfharness give the same durations
  (`tests/test_lh_text.py`).

### 13.4 SAPI pitch / speed -> engine steps (LHSAPI30)

`CModeITTSAttributes::PitchSet` and `::SpeedSet` map a SAPI value to a step 1..9 (sub_10023d5f). The step is
1 + the first index i with `table[i] >= value`, or 9 when there is none.

* **Tables:** 9 int32 per language, at a stride of 0x24.
* **Language index:** the position of the engine name in the table at 0x1003a67c, 0x1e bytes per name.
* **Pitch tables:** female 0x1003b858, male 0x1003ba08.
* **Speed tables:** female 0x1003bd68, male 0x1003bbb8.
* **Default:** `table[4]` is the engine default that `ITTSAttributes` reports. Examples are British English
  male pitch 65..105 (default 85) and speed 120..330 (default 180), and German male speed 86..220 (default
  122).

`voiceforge.lh.backend.SAPI_STEP_TABLES` holds the values for the 9 languages (generated from the DLL). In
text, tags must be separated by a space: with `\Pit=180\\Spd=152\` the wrapper reads the `\\` as an escaped
backslash and speaks "Spd=152".

**Step sizes [C].**

* **Speed.** One speed step changes durations by (13 - step) / 8. Steps 1..9 are 0.67, 0.73, 0.8, 0.89, 1,
  1.14, 1.33, 1.6 and 2.0 times the default speed. Step 9 (2.0x, e.g. English SAPI speed 330, the
  `ITTSAttributes` maximum of all 18 voices) can only be reached by a settings-only character: a patched DLL
  is limited to rate offset 3 (speed 1.6), because a larger offset plus MS Agent's step 9 would give
  zero-length phones (§5.1).
* **Pitch.** One pitch step is 8 period-table indices = 2 semitones in every voice (§5.2). The **Japanese
  voices add 4 more indices per step**: `Jpjvm160.dll` also hands the step to its intonation model
  (`vfTuneSpkr` stores it at +0x4b2c, the call at VA 0x64a649f9 copies it to a global, and the breakpoint
  code at 0x64a68bad adds `4*step - 20` to every intonation target). A Japanese step is therefore 12 indices
  = 3 semitones. `backend.step_semitones(lang, step)` uses that.
* **Measured** (median F0 with a YIN estimator, one calibration sentence per language, direct route, steps
  relative to step 5): every non-Japanese voice moves 1.85-2.18 semitones per step at steps 3, 4, 6 and 7,
  and -7.6..-9.1 / +7.6..+8.3 semitones at steps 1 / 9. Japanese moves 2.85-3.03 semitones per step, and
  -11.3..-11.8 / +10.7..+11.3 at steps 1 / 9. The F0 range is slightly compressed at the extremes, and the
  values depend a little on the text. Script: `research/build_scripts/lh_character/f0steps.py`.

## 14. Character design (`voiceforge.lh.design`, `voiceforge.lh.presets`, `voiceforge.lh.backend`) [C]

* **Target.** Everything targets **speaker preset 1**, the only preset SAPI and MS Agent use (the SAPI mode
  always sets speaker 1). A different preset 2..9 is copied into slot 1, including its VQ record in the
  English build.
* **Pitch.** Pitch goes into the preset-1 offset at 4 units per semitone. Whatever falls outside the safe
  range (§5.2) goes into the pitch table.
* **Speed.** Speed goes into the preset-1 rate offset: durations × (8 - rate) / 8, so 1/8 steps.
* **Intonation range.** This is a pitch-table remap `PT'[i] = PT[c + (i - c)·s]` around the median
  utterance index `c = 146 + preset offset`. That index is the measured median F0, 9 indices above
  `default_f0`'s 137. With `s = 0` every target gets the same period, which gives a monotone robot voice:
  the F0 interquartile range drops from 5.5 to 0.16-0.5 semitones in all 9 languages. With `s = 1.5` it
  widens to 7.6 semitones (English male, measured). The table is shared by all presets and tune steps, so
  `s < 1` also narrows MS Agent pitch changes.
* **Fast table-only save.** A table-only design patches the tables in a copy of the image:
  `VoiceFont.save(repack='auto' | False)`. The file keeps its size and layout, and saving takes 0.1 s
  instead of 1.3 s. Segment edits (formants, breathiness, gain) still re-pack.
* **Level match.** The character backend measures the level of a calibration sentence (active RMS) against
  the stock voice and scales the volume table. It runs once more when the design clips. Over all 72 preset
  builds the active RMS stays within 2.6-7.0 k and clipping stays ≤ 0.05 % of samples.
* **Presets.** There are 8 presets (robot, wizard, kid, parrot, giant, old sage, alien, ghost). All 72
  preset × language builds were built and rendered through lhtext: 72 of 72 OK (`Decompiled/demo/L1/
  preset_verification_*.json`).
* **Settings-only characters.** A character that changes only pitch / speed, in whole steps (2 semitones, 3
  for Japanese; speeds 0.67..2.0, §13.4), needs no DLL: MS Agent gets the SAPI values `table[step-1]` from
  §13.4. In mode `auto` the backend picks this route only when pitch is within 0.5 semitones and speed within
  3 % of a step, so the route never changes the pitch by more than that when another setting moves.
* **MS Agent settings and tags.** A patched DLL is designed for the engine defaults (`table[4]`). An `.acs`
  file stores its own Pitch / Speed, and the project's model is that MS Agent passes them to the engine
  [H: MS Agent itself was not run]. Sent as `PitchSet` / `SpeedSet` to the installed engine (sapi4render), the
  values of the stock Merlin (Speed 156 / Pitch 50), Genie and Robby give English speed step 4 (9.5 % slower),
  and Peedy's also English female pitch step 1 (-8.4 semitones). So `agent_settings` always returns the tag
  prefix, also at the engine defaults (`\Pit=85\ \Spd=180\ ` for an English male DLL character). With the
  defaults in front, length and F0 match the default render again (45540 samples, +0.00 st, measured).
* **Build folder.** `build()` refuses a Windows or Program Files folder, a language runtime folder (one
  that holds `ttsmgr32.dll` or the language's core DLL, including the staged copies in `<work>/lhrt`) and a
  folder whose voice DLL would be the stock voice itself. Without that check, a build into
  `extracted/lhttseng` replaced `Engvm160.dll`, and every later preview read the patched values as
  "stock". Build results store absolute paths.
