# MS SAPI 4 voice: the `Inventory` stream (acoustic units)

Engine: `msttssyn.dll`, "Microsoft Speech Build 4.0.4.2512", image base `0x63670000` (the copies in
the three installers and the installed copy are identical). Voices: `sam.vce`, `female.vce` (Mary),
`male.vce` (Mike).

VoiceForge module: `voiceforge.ms.inventory` (tests: `tests/test_ms_inventory.py`).
Curated from `Decompiled/notes/ms-inventory.md`, with the review corrections folded in (marked
**[review]**).

Status legend: **[C]** confirmed by disassembly and by working code or a measurement; **[D]**
disassembly only; **[H]** hypothesis.

Terminology:

* **unit**: one inventory entry = one senone (one CART leaf). Phone-sized pieces of real speech,
  about 30-200 ms.
* **frame**: one pitch period (voiced) or one stretch of noise (unvoiced). Frames are
  pitch-synchronous and variable-length.
* **period** `v`: `v > 0` voiced frame of pitch period `v` samples; `v <= 0` unvoiced frame of `-v`
  samples.
* **set A / set B**: excitation-spectrum codebooks; A is absolute, B is added to the previous
  voiced frame's spectrum.

---------------------------------------------------------------------------------------------------

## 1. Engine code map

| VA | What |
|---|---|
| `0x63681688` | Per-voice synthesiser init; opens `L"Inventory"` (`STGM_READ\|STGM_SHARE_EXCLUSIVE`) at `0x63681722`. The inventory is cached per voice in `[0x63738bc0][voice]+0x20` (critical section `0x63738ba8`). |
| `0x636720f4` | Inventory loader `Inventory* __stdcall(IStream*)`: header, 3 x N codebooks, unit table. |
| `0x63672010` | Header reader; allocates the 0x44-byte object and builds the noise, sine and window tables. |
| `0x63671f8d` | Codebook reader `{int n, int dim, float data[n*dim]}`. |
| `0x636719fa` | **Unit decoder** `DecUnit* __stdcall(int unit, Inventory*, Synth*)`. |
| `0x63675c05` | Period escape-code decoder. |
| `0x63678470` | LSF -> LPC (impulse-response method, double precision); qsorts non-increasing vectors (`0x63688708`). |
| `0x6368874c` / `0x636887a7` | Write / add a codebook vector into the packed 512-point spectrum (set A / set B). |
| `0x63684b60` | Inverse real split-radix FFT (packed "halfcomplex" input, divides by N). |
| `0x6368864b` | Wrap a 512-sample IFFT output into one period of length L. |
| `0x63675d45` / `0x63675c95` | int8 Gaussian noise table (Box-Muller on MSVCRT `rand`). |
| `0x636850c0`, `0x63685172` | Sine table (`fft_size*8` bytes) and cross-fade window `w[i] = 0.5(cos(pi i/N)+1)`, `N = fft_size`. |
| `0x636715e2` | Per-segment synthesis; unit 0 = silence. |
| `0x63681cb2` | Builds the synthesis request; the unit is the `short` at segment+0x10 **(signed 16-bit)**. |

None of the `ISequentialStream::Read` results are checked: a short stream gives garbage, not an
error, so a writer must be exact.

---------------------------------------------------------------------------------------------------

## 2. Byte layout

Little-endian; `int32` signed, `float32` IEEE single. No padding or alignment anywhere.

### 2.1 Header (28 bytes)

| Off | Type | Name | Stock value | Engine use |
|---|---|---|---|---|
| 0x00 | int32 | `sample_rate` | 22050 | `inv+0x04`; seconds -> samples; **length of the noise table**. Must equal the VcHeader `nSamplesPerSec`. |
| 0x04 | int32 | `lpc_order` | 20 | LSFs per frame = LPC order. |
| 0x08 | int32 | `n_lsf_cb` | 6 | split-VQ LSF codebooks = LSF index bytes per frame. |
| 0x0C | int32 | `n_exc_cb_a` | 11 | set-A codebooks = bytes per "first" voiced frame. |
| 0x10 | int32 | `n_exc_cb_b` | 13 | set-B codebooks = bytes per "continuing" voiced frame; 0 = always set A. |
| 0x14 | int32 | `fft_size` | 512 | excitation spectrum length; **<= 512** (stack buffers; refused at `0x63671a13`); also sizes the sine table and cross-fade window. |
| 0x18 | int32 | `fft_log2` | 9 | passed to the IFFT; must be log2(`fft_size`). |

### 2.2 Codebooks

`n_lsf_cb + n_exc_cb_a + n_exc_cb_b` records, in that order: `int32 n; int32 dim; float32 data[n*dim]`
(row-major).

| Group | Count | n | dims | Content |
|---|---|---|---|---|
| LSF | 6 | 256 | 3,3,3,3,4,4 (sum 20) | Line-spectral frequencies in **cycles/sample**. Frame LSF vector = `cb0[i0] ‖ ... ‖ cb5[i5]`. Each split covers a rising band (cb0 0.001-0.10 ... cb5 0.36-0.47). |
| A | 11 | 128 | 10,10,16,22,28,32,36,40,60,100,156 (half-sum 255) | Absolute excitation spectrum of one period: codebook k covers `dim/2` consecutive FFT bins (first half real parts, second half imaginary parts), starting at bin 1. |
| B | 13 | 128 | 10,10,10,12,12,14,18,32,36,40,60,100,156 (half-sum 255) | Differential spectrum, added to the previous voiced frame's. |

Stock offsets: LSF 0x1C-0x504B, set A from 0x504C, set B from 0x44CA4, unit table at 0x8490C. Each
voice has its own codebooks; every entry is used.

### 2.3 Unit table

```
int32  n_units          N   (Sam 3365, Mary 3333, Mike 3333)
int32  table_bytes      4*(N+1) + total unit bytes   (the stream ends exactly here)
int32  offset[N+1]      byte offset of unit i relative to the END of this array
byte   unit_data[...]   units 0..N back to back
```

* The loader reads `n_units` and `table_bytes`, mallocs and reads `table_bytes`, and adds
  `buffer + 4*(N+1)` to each of the **N+1** offsets.
* **Offsets are cumulative** **[review]**: `offset[0] = 0`, `offset[i+1] = offset[i] + len(unit i)`,
  and `offset[N]` is the start of the **last** unit, which runs to the end of the stream. Lengths are
  not stored and the decoder never needs them; there are no gaps.
* **Unit 0 is empty** (`offset[0] = offset[1] = 0`): index 0 means silence (`0x636715f2` outputs zeros
  and resets the filter memory) and is never decoded.
* Valid indices are 1..N. The decoder rejects only negative indices; an index > N reads outside
  the table. **N <= 32767**, because the synthesis request carries the unit as a signed 16-bit
  value **[review]**.
* An empty unit in the middle would decode the following unit's bytes; writers must not produce
  one.

### 2.4 Unit record

```
int32   n_frames                          nf >= 1 (stock 2..151)
code    period[nf]                        escape-coded signed ints (section 3)
uint8   lsf_idx[nf][n_lsf_cb]             frame-major
float32 gain[nf]
for each frame f with period[f] > 0:
    uint8 exc[n_exc_cb_a]   if f == 0 or period[f-1] < 0 or n_exc_cb_b == 0    (set A)
    uint8 exc[n_exc_cb_b]   otherwise                                          (set B)
```

Unvoiced frames have no excitation bytes. The set rule is exactly the engine's test at
`0x63671c1c..0x63671c3b` (a previous period of 0 selects set B). Every unit of every stock voice
parses with no byte left over. [C]

---------------------------------------------------------------------------------------------------

## 3. Period escape code (`0x63675c05`, base 0)

```
c = next byte
if c == 0x7F:  v = 127;  repeat { b = next byte (signed); v += b } while b == 0x7F
elif c == 0x80: v = -128; repeat { b = next byte (signed); v += b } while b == 0x80
else:          v = (signed char)c                          # -127..126
```

The loop adds the following byte as long as the byte just consumed was the escape byte. Canonical
encoder (reproduces every stock byte):

```
v >= 127 : 0x7F, r = v-127; while r >= 127: emit 0x7F, r -= 127; emit r
v <= -128: 0x80, r = v+128; while r <= -128: emit 0x80, r += 128; emit r & 0xFF
else     : emit v & 0xFF
```

Examples: `7F 4F` = 206, `7F 7F 0B` = 265, `7F 7F 00` = 254, `80 94` = -236, `80 A5` = -219, `3C` = 60.

---------------------------------------------------------------------------------------------------

## 4. Decoding a unit (`0x636719fa`)

Output `DecUnit` (0x20 bytes): `nFrames`, `total` (= sum round(|period|)), `order`, `float* period`
(negated for voiced frames when the whisper flag is set), `float* coef[nf*(order+1)]` (A(z), coef[0]
= 1), `float* exc[total]`, `float* gain`.

### 4.1 Spectral envelope

Per frame: concatenate the 6 rows into `lsf[20]`; `0x63678470` qsorts it if any `lsf[i] <=
lsf[i-1]` (split boundaries can cross: 21-152 frames per voice) and builds A(z) with the
impulse-response method in double precision. Identical (within 1e-7) to `A = (P+Q)/2`,
`P = (1+z^-1) prod_{i even}(1 - 2cos(2 pi lsf_i) z^-1 + z^-2)`, `Q = (1-z^-1) prod_{i odd}(...)`.

Synthesis filter (`0x636712d5`): `y[n] = x[n] - sum_{k=1..p} a_k y[n-k]`, memory carried across frames
and units.

### 4.2 Voiced excitation (`period > 0`)

A local `float S[512]` persists across the frames of a unit.

1. Set A: `S[:] = 0`.
2. `pos = 1`; for each codebook k of the set: `vec = cb_k[idx]`, `h = dim_k/2`;
   `S[pos .. pos+h-1] (=|+=) vec[0..h-1]` (real parts of bins pos..pos+h-1) and
   `S[N-pos-h+1 .. N-pos] (=|+=) vec[h..2h-1]` (imaginary parts of bins pos+h-1 down to pos: bin k's
   imaginary part lives at `S[N-k]`); `pos += h`. Set A assigns, set B adds. Bins 0 and N/2 stay 0.
3. Inverse real FFT of a copy of S (`0x63684b60`, divides by N) = `numpy.fft.irfft(X, 512)` with
   `X[k] = S[k] + j S[N-k]`. [C]
4. Multiply by `gain[f]`.
5. Wrap into the period (`0x6368864b`): `m = min(N/2, L)`, `out[0:m] = x[0:m]`, `out[m:L] = 0`,
   `out[L-m:L] += x[N-m:N]` (the pulse sits at the pitch mark; periods > 512 get a gap of zeros).

Typical scale: `sum |X_k|^2` about 420-455; excitation RMS about 0.09-0.13 x gain. Median voiced gains:
Sam 2969, Mary 1036, Mike 1463.

### 4.3 Unvoiced excitation (`period <= 0`, or every frame with the whisper flag)

```
if noise_pos + L >= sample_rate: noise_pos = 0
exc[i] = noise[noise_pos + i] * (gain[f] * 0.02)     (float32 product)
noise_pos += L                                       (synth+0x20, persists across units)
```

So **an unvoiced length must be < `sample_rate`** **[review]**, otherwise the read overruns the
table.

`noise` is `int8[sample_rate]`, built at load time: Box-Muller on MSVCRT `rand()` (LCG
`x = x*214013 + 2531011`, output `(x>>16) & 0x7fff`, seed 1): `u1, u2 = rand()/32768`,
`r = sqrt(-2 ln(1-u1))`; samples alternate `float(r cos 2 pi u2)` and `float(r sin 2 pi u2)`, are
multiplied by 50, rounded half away from zero and stored as the **low byte** (about 1% wrap). RMS
49.68. With seed 1 the table matches the DLL exactly. [C] Inside the real engine other code may
consume `rand()` first. [H]

### 4.4 Natural-prosody resynthesis

For each frame, filter its excitation (length |period|) with its A(z). The output is int16-scaled
(stock peaks 3k-24k). At run time the engine re-times and re-pitches each period before filtering
(see ms-dsp; `voiceforge.ms.synth`).

---------------------------------------------------------------------------------------------------

## 5. Units and the rest of the voice

* **Senone record k (0-based) is inventory unit k+1.** [C] Records are grouped by phone in
  PhoneFile order with local indices 1..K, so `unit = sum(senone counts of earlier phones) +
  local_index`. Correlation of `dur_mean` with the unit duration: 0.940 / 0.941 / 0.929.
  `+NOISE+`, `SIL`, `SILb`, `SILe` have no senones (silence is unit 0). See ms-cart.md.
* N must be >= the number of senones; the extra units are reachable only through AltUnits.
* **Sam's 32 extra units (3334-3365)** are forced by the two AltUnits entries ("Hello, I am Merlin,
  your Windows assistant" and "Merlin"). The codes `0xCD07` / `0xCD19` in the first entry are
  **not** heap garbage **[review, corrected from the original note]**: the engine masks the unit id
  with 0x1FFF and uses the high bits as opcodes; 0xC000 = "substitute the phone" (EH0 -> AW1 and
  OW0 -> EY1), units 3335 and 3353. No negative unit reaches the decoder.

---------------------------------------------------------------------------------------------------

## 6. Per-voice numbers

| | Sam | Mary | Mike |
|---|---|---|---|
| stream bytes | 1,395,733 | 1,823,046 | 1,710,079 |
| SHA-1 prefix | `b029893c71b4` | `e707148f4c38` | `1967d702f0b5` |
| n_units | 3365 | 3333 | 3333 |
| frames | 36,728 | 58,601 | 51,308 |
| frames/unit min/mean/max | 2 / 10.9 / 47 | 3 / 17.6 / 151 | 2 / 15.4 / 63 |
| voiced (set A / set B) | 29,809 (3,196 / 26,613) | 45,655 (3,669 / 41,986) | 41,078 (3,405 / 37,673) |
| unvoiced | 6,919 | 12,946 | 10,230 |
| voiced period range | 88-595 | 2-564 | 3-476 |
| unvoiced length range / median | 99-729 / 191 | 55-415 / 113 | 73-492 / 153 |
| speech in the inventory | 346 s | 326 s | 377 s |

---------------------------------------------------------------------------------------------------

## 7. Writing an Inventory: constraints (`inventory.validate()`)

Errors (the engine would misbehave or crash):

* `fft_size <= 512`, `fft_log2 = log2(fft_size)`;
* `sum(LSF dims) == lpc_order` and `<= 30` (stack buffer);
* every excitation dim even; each set's `sum(dim/2) <= fft_size/2 - 1`;
* every codebook `n <= 256` (one index byte); no NaN/inf;
* **every LSF codebook value strictly inside (0, 0.5)** cycles/sample **[review]**;
* unit 0 empty; units 1..N non-empty; **N <= 32767** **[review]**;
* `n_frames >= 1`; arrays consistent with `n_frames`; every index below its codebook's `n`;
* no period 0 (a zero-length frame makes the next voiced frame use set B on a stale spectrum);
* **every unvoiced length < sample_rate** **[review]**;
* **every voiced period < sample_rate** too **[review 2]**: with the whisper flag (effect 1) every
  frame is excited from the `sample_rate`-long noise table (section 4.3), so a longer voiced period
  overruns it (the engine reads past the table; `synth` refuses the variant);
* each voiced frame carries exactly the codes of its set.

Warnings: odd LPC order; LSF codebook entries whose adjacent values are closer than 1e-3
**[review]** (near-unstable filters; stock entries are >= 2e-3 apart); frames with two identical
LSFs after sorting.

Cross-stream checks (in `MSVoice.validate()`): Inventory rate == VcHeader rate; N >= the trees'
unit count; **every unit the engine computes from the trees, `offsets[p] - nBase + local + 1`,
lies in 1..N** **[review 2]** (shifted TreeImage offsets crashed the engine although the senone
count still matched); AltUnits-forced units exist.

Other facts for writers:

* Keep 22050 Hz / order 20 / FFT 512: the rest of the engine (VcHeader wave format, the rate
  converters chosen at `0x63681797`) assumes it.
* Codebooks can be retrained freely (plain float arrays). A new voice may also reuse a stock
  voice's codebooks and encode its own units against them.
* Frames are pitch-synchronous; each voiced frame starts at a pitch mark.

Baseline encoder (`inventory.analyze_unit`): LPC (Hamming window ~2.5 periods) -> LSF -> split VQ;
residual through the quantised A(z); voiced periods centred around t=0 in 512 points, normalised to
`sum |X|^2 = 450`, coded closed-loop with set A or B, gain by least squares; unvoiced gain = residual
RMS / (noise RMS x 0.02). Re-encoding stock units gives 4-13 dB waveform SNR. The
analysis-by-synthesis encoder is `voiceforge.ms.encoder`.

---------------------------------------------------------------------------------------------------

## 8. Verification

1. Round trip: `serialize(parse(x)) == x` for all three voices (`test_round_trip_and_validate`).
2. Engine oracle: a 32-bit harness ran the DLL's own loader (RVA 0x20f4) and unit decoder (RVA
   0x19fa) on all 10,031 units: noise table identical, periods and gains identical, LPC within
   1.2e-7, excitation within 2.5e-7 relative. `Decompiled/reference/ms_inventory/*.json` keep the
   DLL output for units 1, 5, 6, 600, 1600 of each voice; `test_reference_vectors` replays them.
3. Writer accepted by the engine: units re-encoded and written with `serialize` were decoded by the
   DLL identically; whole voices re-serialised by VoiceForge render PCM-identical in the real
   engine (`tests/test_ms_voice.py`, `TestRealEngine`).

## 9. VoiceForge API

`Codebook(data)`, `Unit(index, period, lsf_idx, gain, exc, extra)`, `Inventory(...)`; `parse`,
`serialize`, `serialize_unit`, `validate`; `decode_period`, `encode_period`; `unit_lsf`, `unit_lpc`,
`lsf_to_lpc`, `lpc_to_lsf`, `noise_table`, `halfcomplex_irfft`, `unit_excitation`, `lpc_filter`,
`synth_unit`; `quantize_lsf`, `encode_voiced_frame`, `lpc_analysis`, `analyze_unit`, `make_unit`;
`kmeans`, `train_lsf_codebooks`, `train_exc_codebooks`; `summary`, `unit_track`;
`codebook_arrays`, `unit_arrays`, `from_arrays`, `to_npz`, `from_npz`.

## 10. Open questions

* Re-timing / re-pitching and post filters are in ms-dsp.
* The meaning of Senone `e1`/`e2` is a hypothesis (ms-cart 5).
* The original training procedure (window, pitch marking, codebook training) is unknown; the
  decoder does not depend on it.
