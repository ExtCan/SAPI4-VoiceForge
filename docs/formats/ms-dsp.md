# MS TTS synthesis back-end (DSP) — `msttssyn.dll` waveform generation

Engine: `msttssyn.dll`, "Microsoft Speech Build 4.0.4.2512", 32-bit, image base `0x63670000`.
The copies in the three installers and the installed copy are identical (MD5 `306131d8…e75163`).
Voices: Sam (`sam.vce`), Mary (`female.vce`), Mike (`male.vce`). All run at 22050 Hz with LPC order 20.

> Curated copy of `Decompiled/notes/ms-dsp.md` for VoiceForge. Changes against the notes: the reverb
> preset-7 delay jitter (section 8.3, found by B5 and verified on the real engine), the segment
> builder reproduced from engine dumps (section 15) and the package mapping (section 16). The
> package implementation is `voiceforge.ms.synth` (back end), `voiceforge.ms.prosody` (segment
> builder and prosody model) and `voiceforge.ms.pipeline` (speaking paths).

**Status: fully understood and reproduced bit for bit.** The Python re-implementation
(`voiceforge/ms/synth.py`, ported from the research prototype) gives the **same output bits** as the original machine code
(IEEE-754 float32 output buffer, compared word for word) for:

* random prosody scripts on all three voices (F0 targets 30–400 Hz, duration ratio 0.5–2, amplitude
  contours, silences, whisper mode);
* every primitive (unit decoder, LSF→LPC, split-radix IFFT, period mapping);
* all CFG post-effects (FIR, IIR, the 7 reverb presets, reverb in-loop taps);
* the four output sample-rate converters.

The comparison used `ms_dsp/oracle/dspprobe.exe`, a 32-bit harness. It `LoadLibrary`s a copy of the
DLL and calls the internal routines by address (section 12). The self-test result was 131/131 checks
passed. Edge cases also match, for example duplicate prosody time points, which divide by zero inside
the engine.

It is also **rounding-exact against real SAPI4 output** of the engine. Period by period, the word
"Hello" in Sam's and Mary's reference renders is reproduced with residual = int16 rounding noise.
One whole segment is sample-identical (sec. 12.1).

Terminology follows [ms-inventory.md](ms-inventory.md):

* **unit**: one inventory entry (one senone). Unit 0 means silence.
* **frame** or **source period**: one pitch period (voiced) or one stretch of noise (unvoiced) of a
  unit.
* **set A**: the absolute excitation-spectrum codebooks (11 books).
* **set B**: the differential excitation-spectrum codebooks (13 books).

Notation: `f32(x)` means rounding to IEEE single, which is what an x87 `fstp dword` does. `ftol(x)` is
MSVCRT `_ftol` (truncation toward zero; NaN, ±inf and out-of-range values give `-2^31`). The FPU runs
with 53-bit precision control (the Windows default), so every x87 arithmetic step is an IEEE double
operation. Values are rounded to float32 only where the code stores them to memory. This document
marks those points wherever they matter for bit-exactness.

---------------------------------------------------------------------------------------------------

## 0. The model in one paragraph

The engine uses **pitch-synchronous residual-excited LPC**. The excitation pulse of each period is
coded in the frequency domain, as a 512-point DFT.

Each unit is a sequence of frames. Every frame carries:

* 20 LSFs (6-way split VQ) that are turned into an all-pole filter `1/A(z)`;
* a float gain;
* a signed length.

A **voiced** frame (length = pitch period `L`) also carries a 512-point excitation spectrum. It is
coded with set A (absolute) or set B (added to the previous frame's spectrum). After an inverse real
FFT and gain scaling, the 512-sample pulse is **folded** into `L` samples: the main pulse sits at
sample 0 of the period and its "negative-time" half goes to the end of the period. An **unvoiced**
frame takes `L` samples from a fixed 1-second table of int8 Gaussian noise, multiplied by `gain·0.02`.

At run time the back-end builds a **new train of pitch periods** on the output time axis. Their
lengths come from the F0 contour (≤ 5 linear-interpolated targets in Hz). Each new period re-uses one
source frame, so source frames are repeated or skipped to reach the requested segment duration. This
is TD-PSOLA-like period repetition/deletion with **no overlap-add**. A period whose length changes is
re-shaped by a raised-cosine **head/tail cross-fade**.

The new excitation is multiplied by an interpolated amplitude contour. It is then filtered with the
`1/A(z)` **of the source frame it came from**. Coefficients are not interpolated, and the filter
memory carries over across periods and units.

Optional per-character post-effects follow ("CFG": FIR, IIR, Schroeder all-pass reverb). The floats
are already on the int16 scale: they are clipped to [-32768, 32767] and rounded. There is **no
pre-/de-emphasis, no post-filter and no overlap-add anywhere**.

```
 Segment S (unit, dur, t[5], f0[5], amp[5])            0x63681cb2
        |  times = t*dur*22050, f0 = (float)short, amp
        v
 0x636719fa decode unit u ------------------------------------------------------------+
   periods[n] (+ voiced / - unvoiced), A_i(z) (LSF->LPC 0x63678470), gain[n],          |
   exc[sum|period|] (voiced: spectrum -> IFFT 0x63684b60 -> *gain -> fold 0x6368864b;  |
                     unvoiced: noise table * gain*0.02)                                 |
        v                                                                               |
 0x636710da pitch marks: new period lengths Lt[k], source index map[k], reverse flag   |
        v                                                                               |
 0x63671429 excitation: for k: place source period map[k] into Lt[k] samples           |
            (copy / reverse / cross-fade 0x6367131b) * amp(t_k)                         |
        v                                                                               |
 0x636712d5 all-pole 1/A_map[k](z), memory carried across periods/units  <-------------+
        v
 [flags&2 FIR 0x63671943] [flags&4 IIR 0x636719a0] [flags&8 reverb 0x63680189]
        v
 [rate converter 22050->8000/16000 ...]  ->  clip [-32768,32767]  ->  int16 (fistp) / uint8
```

---------------------------------------------------------------------------------------------------

## 1. Engine code map (DSP-relevant routines)

| VA | Convention | Routine |
|---|---|---|
| `0x63681688` | thiscall voice | Voice synthesizer init. Loads `VcHeader` and `Inventory` (0x636720f4, cached per voice in `[0x63738bc0][voice]+0x20`), chooses the rate converter (sec. 9.3), and inits the synth object with `0x63671063(inv)`. |
| `0x63671063` | thiscall synth, 2 args | Synth init: `+0 inv`, `+4 (float)inv.sr`, `+8 order`, mallocs `+0x14` filter memory (order+1) and callocs `+0x38` (order+1), zeroes `+0x10,+0x18,+0x1c,+0x20,+0x24`. |
| `0x63681ede` | thread proc | Synthesis thread message loop: msg 4 = segment → `0x63681cb2` then `0x63681b7e`; msg 8 = end of utterance → reset the rate converter; msg 0x0c = `\Chr=` selects a CFG by name; msg 0x14 = silence of N ms; msg 0x19 = CFG back to "Normal". |
| `0x63681cb2` | thiscall voice, 3 args | **Segment driver**: S → request R, buffer sizing and retry, rate conversion, clipping (sec. 3, 9). |
| `0x63681b7e` | thiscall voice, 2 args | Final PCM conversion (`0x63671ebc` int16 / `0x63671eee` uint8) and audio queue. |
| `0x636715e2` | thiscall synth, 1 arg (R*) | **Per-segment synthesis** (sec. 4–8). |
| `0x636719fa` | stdcall (unit, inv, synth) | Unit decoder → `DecUnit` (sec. 5). |
| `0x63675c05` | stdcall | Period escape-code decoder (ms-inventory §3). |
| `0x63678470` | stdcall (lsf, lpc, order, idx) | LSF → A(z) (sec. 5.1). `0x63688708` = monotonic check + `qsort`. |
| `0x6368874c` / `0x636887a7` | stdcall | Set-A write / set-B add of one codebook vector into the half-complex spectrum. |
| `0x63684b60` | stdcall (x, n, log2n, sintab) | Inverse real split-radix FFT, Sorensen IRVFFT (sec. 5.3). |
| `0x636850c0` / `0x63685172` | stdcall | Sine table `sin(πk/512)`, k<1024 (`inv+0x34`) / raised-cosine fade table (`inv+0x38`). |
| `0x636886c6` / `0x6368864b` | stdcall | Scale by gain / fold 512 samples into one period. |
| `0x63675d45` / `0x63675c95` | stdcall | int8 noise table (`inv+0x3c`) / Box–Muller Gaussian on MSVCRT `rand`. |
| `0x636710da` | stdcall, 12 args | **Pitch-mark (new period) generator** (sec. 6.2). |
| `0x63671429` | stdcall, 13 args | **Excitation builder** (sec. 6.3). |
| `0x636713b8` | stdcall, 8 args | Place one period: reverse / copy / length change, then × amplitude. |
| `0x6367131b` | stdcall, 6 args | Period length change by head/tail raised-cosine cross-fade (sec. 6.4). |
| `0x63671e96` / `0x63671e79` | stdcall | Reversed copy / in-place scale. |
| `0x636712d5` | stdcall (a, order, mem, x, n) | **All-pole synthesis filter** (sec. 7). |
| `0x63671943` / `0x636719a0` | stdcall (x, n, coef, mem, len) | CFG FIR / IIR post-filter (sec. 8). |
| `0x6367fee8`…`0x63680189` | thiscall | CFG reverb object (sec. 8.3). |
| `0x636819e6` | thiscall voice, 1 arg | Applies CFG number n: parses its records and sets the synth flags (sec. 8.1). |
| `0x636781cf`, `0x63677f07`, `0x63678333`, `0x6367806b` | thiscall | Polyphase rate converters (sec. 9.3). |
| `0x636871a4` | thiscall prosody | Builds the 0x50-byte segment records S from the prosody targets (sec. 3.2). |
| `0x63685471` | thiscall voice | Voice loader. Reads PhoneFile, TreeImage and Senone; builds the per-unit table `{dur_mean, dur_sd, e1, exp(e1−e2)}` used for the duration and amplitude targets. |
| `0x63671e49`, `0x63671f31` | stdcall | Σ\|x\| / max\|x\| over the period array. Both are called from 0x636710da / 0x636715e2, but **their results are discarded** (dead computations). |

---------------------------------------------------------------------------------------------------

## 2. Data structures

### 2.1 Synth object (`voice+0x24`, the `this` of 0x636715e2)

| Off | Type | Meaning |
|---|---|---|
| +0x00 | Inventory* | parsed Inventory (ms-inventory §1) |
| +0x04 | float | sample rate (22050.0) |
| +0x08 | int | LPC order (20) |
| +0x0c | int | **pitch mode**. The driver writes 1 before every call (`0x63681dbe`). 0 would treat the F0 values as period-scaling factors (sec. 6.2). |
| +0x10 | DecUnit* | unit currently being synthesized (freed at the end) |
| +0x14 | float[order+1] | **all-pole filter memory**. Persists across periods and units; cleared only by a silence segment. |
| +0x18 | float* | output buffer (owned by the driver) |
| +0x1c | int | output buffer capacity in samples |
| +0x20 | int | **noise table read position**. Persists. |
| +0x24 | uint | **effect flags**: bit0 whisper, bit1 FIR, bit2 IIR, bit3 reverb (set by CFG, sec. 8.1) |
| +0x28 | float* | FIR/IIR memory (len floats, zeroed when the CFG is applied) |
| +0x2c | float* | FIR/IIR coefficients (points into the CFG record) |
| +0x30 | int | FIR/IIR length |
| +0x34 | Reverb* | reverb object (sec. 8.3) |
| +0x38 | float[order+1] | copy of the last A(z) used. Written at `0x636718c1`, never read by the DSP. |

### 2.2 Request R (0x20 bytes, built on the stack of 0x63681cb2)

| Off | Type | Meaning |
|---|---|---|
| +0x00 | char* | phone name (strcpy of S+0). Passed to 0x636710da but unused. |
| +0x04 | int | unit index (sign-extended `short` S+0x10). 0 = silence. |
| +0x08 | float | duration in seconds (S+0x14) |
| +0x0c | int | number of prosody points n (S+0x18, 0…5) |
| +0x10 | float[n] | point positions **in output samples**: `f32(t_i · dur · sr)` (x87 double product, `0x63681d7c`) |
| +0x14 | float[n] | F0 in Hz: `(float)(short)S.f0[i]` |
| +0x18 | float[n] | linear amplitude multiplier `S.amp[i]` |
| +0x1c | int | out: number of samples produced |

### 2.3 Segment S (0x50 bytes, message type 4; produced by 0x636871a4)

`char name[16]` @0, `short unit` @0x10, `float dur_s` @0x14, `int n` @0x18, `float t[5]` @0x1c
(fraction of the duration, 0…1), `short f0_hz[5]` @0x30, `float amp[5]` @0x3c. For a silence
message (type 0x14) the engine builds `name="SIL"`, `unit=0`, `n=0`, `dur = ms·0.001`.

### 2.4 DecUnit (0x20 bytes, from 0x636719fa)

`+0 n`, `+4 total = Σ ftol(|period|)`, `+8 order`, `+0xc float period[n]`, `+0x10 float A[n][order+1]`,
`+0x14 float exc[total]`, `+0x18 float gain[n]`. Layout and decoding details are in ms-inventory §4.

---------------------------------------------------------------------------------------------------

## 3. From prosody targets to the request

### 3.1 Driver 0x63681cb2 (CONFIRMED, bit-exact)

```
sr   = (float)voice.sr                                  # 22050
cap_bytes = ftol(ceil(sr * S.dur * 1.5) * 4.0)          # 0x63681ccc..0x63681cec
times[i] = f32(S.t[i] * S.dur * sr); f0[i] = float(S.f0[i]); amp[i] = S.amp[i]
synth.pitch_mode = 1; synth.out = buf; synth.cap = cap_bytes >> 2
while not synth.run(R):           # returns 0 if the new period train needs > cap samples
    cap_bytes *= 2; realloc        #   (decoding already happened -> noise position advanced)
y = rate_convert(y) if a converter exists (sec. 9.3)
y = clip(y, -32768.0, 32767.0)    # 0x63681e9e: >32767 -> 32767.0, <-32768 -> -32768.0
```

The retry path only triggers when the period train overshoots 1.5 × the requested length, which
needs a unit with one dominant frame and a very short duration. It is reproduced by
`render_segments(emulate_buffer=True)` but it is not covered by the oracle test.

### 3.2 Where S comes from: 0x636871a4 (CONFIRMED by disassembly; upstream is the prosody / CART slice)

* **Unit**: `S.unit = TreeImage[+0x30][phone] − PhoneFile.count + leaf + 1` (`0x636874d9`), or a
  direct value. ms-cart covers this.
* **F0**: `S.f0[i] = (short)ftol(target_hz)` (`0x6368754c`). The value is truncated to an integer.
* **Amplitude**:
  `S.amp[i] = rec_amp[i] · (volume / 65535)`, where `volume` is `voice+0x28c` (default `0xFFFF`,
  set at `0x636854e3`; the constant `1.5259021893143654e-05 = 1/65535` is at `0x636a02c8`).
  `rec_amp` is the prosody module's relative amplitude:
  * `0.0` means "default" and is replaced by `sqrt(exp(e1 − e2))` from the unit's Senone record
    (`0x6368733d…0x6368735b`);
  * `> 0` is multiplied by that factor (`0x63687369…0x6368738a`).

  The loader stores `exp(e1−e2)` per unit at `0x63685682`. The Senone record layout is in
  ms-inventory §5. **So a default segment has `amp = exp((e1−e2)/2)`**, which is about 0.8–1.8
  depending on the voice (sec. 11). This acts as a per-unit loudness normalisation toward a target
  log-energy `e1`. HYPOTHESIS: `e2` is the unit's
  own log-energy.
* **Duration** (`0x636873ad…0x63687420`). `d` is the prosody value and `dur_mean` is the Senone
  mean duration in ms:
  * `d == 0` → `d = 1`;
  * `d < 0` → `dur = −d · 0.001` s (absolute ms);
  * `d > 5` → `(d−5) · dur_mean · 0.001`;
  * otherwise `dur = rate · dur_mean · d · 0.001`, where `rate` is `voice+0x280`.

  SIL uses `voice+0x280/+0x284` instead of `dur_mean`.

---------------------------------------------------------------------------------------------------

## 4. Per-segment synthesis 0x636715e2 (CONFIRMED, bit-exact)

```
if R.unit == 0:                                         # silence
    n = ftol(f32(R.dur) * sr); out[0:n] = 0; R.nout = n
    synth.mem[0:order+1] = 0                            # filter reset (0x63671639)
    if flags & 8: reverb.process(out, n)                # reverb tail rings into the silence
    return 1                                            # (FIR/IIR are NOT run on silence)
D = decode_unit(R.unit)                                 # sec. 5
ratio = f32(sr * f32(R.dur) / D.total)                  # target/source length (pitch mode)
Lt[], map[], sign[] = pitch_marks(D.period, ratio, sr, R.times, R.f0, R.n)   # sec. 6.2
R.nout = Σ Lt ; if R.nout > cap: return 0
exc = build_excitation(D, Lt, map, sign, R.times, R.amp, R.n, fade)          # sec. 6.3
o = 0
for k in range(len(Lt)):                                # 0x63671832..0x636718a8
    a = D.A[map[k]]; a[0] = 1.0
    out[o:o+Lt[k]] = allpole(a, exc[o:o+Lt[k]], synth.mem)                   # sec. 7
    o += Lt[k]
copy last a -> synth+0x38
if flags & 2: fir(out, R.nout)   ; if flags & 4: iir(out, R.nout) ; if flags & 8: reverb(out, R.nout)
```

The output length is `Σ Lt` (roughly `dur·sr` ± half a period). It is **not** forced to be exactly
`dur·sr`.

---------------------------------------------------------------------------------------------------

## 5. Unit decoding (0x636719fa): the DSP parts

The byte layout and the set-A/set-B rule are in ms-inventory §2–4. This section adds the exact
arithmetic.

### 5.1 LSF → A(z) (0x63678470)

* **Input**: 20 float32 LSFs (cycles/sample), the concatenation of the 6 LSF codebook rows.
* **Sorting**: if any `lsf[i] <= lsf[i−1]`, the whole vector is `qsort`ed ascending (comparator
  `0x636886e3`).
* **Arithmetic**: everything below runs in double precision.

```
p = order/2
A[i] = -2*cos(2*pi*lsf[2i])        (i < p)   # .rdata 2*pi = 6.283185307179586 (0x6369fea0)
B[i] = -2*cos(2*pi*lsf[2i+1])
s1=s2=t1=t2 = [0]*p ; z = 0
for k in 0..order:
    x = 1.0 if k == 0 else 0.0
    P = x + z ; Q = x - z ; z = x                      # (1 + z^-1) , (1 - z^-1)
    for j in 0..p-1:                                   # cascade of 1 + c z^-1 + z^-2 sections
        P, s2[j], s1[j] = A[j]*s1[j] + s2[j] + P, s1[j], P
        Q, t2[j], t1[j] = B[j]*t1[j] + t2[j] + Q, t1[j], Q
    if k >= 1: a[k] = f32((P + Q) * 0.5)               # stored as -0.5*(P+Q), then negated
a[0] = 1.0
```

This is exactly `A(z) = (P(z)+Q(z))/2` with
`P = (1+z⁻¹)·Π(1 − 2cos(2π·lsf_even)z⁻¹ + z⁻²)` and `Q = (1−z⁻¹)·Π(1 − 2cos(2π·lsf_odd)z⁻¹ + z⁻²)`.
The filter is `1/A(z)`. The Python port uses the same operation order and matches all bits.

### 5.2 Voiced excitation spectrum

`S[512]` is a float32 local buffer that persists across frames within one unit:

* **Set A** frame: `S = 0`. Then for each book, `S[k:k+h] = v[:h]` and `S[512−k−h+1 : 512−k+1] = v[h:]`
  with `h = dim/2`, starting at `k = 1`.
* **Set B** frame: the same placement, but added with `+=`. Each element is stored back as float32.

Bin `k` (`1 ≤ k ≤ 255`) is `X_k = S[k] + j·S[512−k]`. DC and bin 256 are always 0.

### 5.3 Inverse FFT (0x63684b60): Sorensen IRVFFT, bit-exact port in `srfft.py`

`x[n] = (1/512)·Σ_k X_k e^{+j2πkn/512}`, which equals `numpy.fft.irfft(X, 512)` (confirmed with unit
impulses: Re bin → `2cos/N`, Im bin → `−2sin/N`). The implementation works as follows:

* It is in place on float32, in 8 split-radix stages: an L-shaped butterfly with
  `0.70710677 = f32(√½)` (`0x636a0288`) and factors `±2.0` (`0x636a0284`).
* Twiddles are read from the float32 sine table `tab[k] = f32(sin(πk/512))`, with
  `cos θ = tab[k+256]`. In stage s, the twiddle step is `2^s` table entries; the j-th twiddle uses
  `tab[j·step]` and `tab[3·j·step]`.
* Length-2 butterflies come next, then bit reversal, then `x /= 512`.
* Several butterfly temporaries are spilled to float32 stack slots. The port reproduces exactly which
  ones (comments in `srfft.py`); this is required for bit-exactness. `numpy.irfft` differs by
  ≲1e-7 relative.

### 5.4 Gain and fold

```
t = f32(gain[i] * ifft[n])                                  # 0x636886c6
m = min(256, L); y[0:m] = t[0:m]; y[m:L] = 0                # 0x6368864b
for j in L-m .. L-1: y[j] = f32(y[j] + t[512 - L + j])
```

The result: the IFFT sample `n` (`n < 256`) lands at period sample `n`, and the negative-time sample
`n−512` lands at `L + (n−512)`. If `L < 256`, both halves overlap and are summed. If `L > 512`, the
middle `L−512` samples are 0.

### 5.5 Unvoiced excitation

Also used for **every** frame when `flags & 1` (whisper):

```
g = gain[i] * f32(0.02)                      # double product (0x63671db4)
if noise_pos + L >= sr: noise_pos = 0         # reset BEFORE use (0x63671dba)
exc[j] = f32(noise[noise_pos + j] * g); noise_pos += L
```

`noise` holds 22050 int8 values: `round_half_away(50 · N(0,1))`, low byte only. Box–Muller runs on
MSVCRT `rand()` with seed 1:

```
u1 = rand()/32768 ; u2 = rand()/32768
r  = sqrt(-2·ln(1-u1))
out: f32(r·cos 2πu2), then f32(r·sin 2πu2)
```

The table matches the engine exactly. Inside the real engine another `rand()` caller could run first
in the same thread and change it. That is a HYPOTHESIS with no effect on the DSP.

In whisper mode, voiced periods are negated after decoding, so the later stages treat them as
unvoiced: they are never pitch-modified and get the reversed-repeat rule.

---------------------------------------------------------------------------------------------------

## 6. Prosody modification

### 6.1 Contour interpolation (used for both F0 and amplitude)

```
interp(pos, times, vals, n):          # pos = current OUTPUT sample (int)
    j = 1
    if n-1 > 1: while j < n-1 and pos > times[j]: j += 1
    return (vals[j]-vals[j-1])*(pos-times[j-1]) / (times[j]-times[j-1]) + vals[j-1]   # double
```

This is linear interpolation between neighbouring points, with **extrapolation** before the first
and after the last point (the end segments are used). It needs `n ≥ 2`; with `n < 2` the engine
reads past the arrays. Two points at the same time divide by zero (x87 inf/NaN). The Python port
reproduces that.

### 6.2 New period train: 0x636710da (CONFIRMED, bit-exact)

Arguments: `src = D.period`, `ratio`, `sr`, `times`, `f0`, `n`, `pitch_mode`. Outputs are
`Lt[k]` (float), `map[k]` (source frame index) and `sign[k]` (±1.0). In the pseudo-code, `A` is a
double kept on the FPU stack, and `acc`, `te0f` and `thr` are float32 memory variables.

```
A = 0.0; acc = 0.0f; i = 0; pos = 0; rep = 0; flag = 0
loop:
    s = src[i]
    if s < 0:                                    # unvoiced source frame: length kept
        Ls = ftol(-s + 0.5); Lt = Ls; unv = 1
    else:
        F  = interp(pos, times, f0, n)           # Hz at the start of the new period
        Ls = ftol(s + 0.5)
        if pitch_mode:
            Lt = ftol(sr / F)                    # truncation
            if Lt > 2*Ls: Lt = 2*Ls              # at most one octave down ...
            if Ls > 2*Lt: Lt = Ls // 2           # ... and one octave up
        else:
            Lt = ftol(Ls / F + 0.5)              # F acts as a period scale factor
        unv = 0
    te0  = Lt * -0.5 / ratio                     # double; te0f = f32(te0)
    thr  = f32(Ls + acc)                         # end of source frame i on the source time axis
    skip = (A - te0) > thr                       # centre of the new period beyond frame i ?
    if not skip:                                 # EMIT a new period
        flag = unv and (rep & 1)                 # 2nd use of an unvoiced frame -> reversed
        pos += Lt; rep += 1
        A   += Lt / ratio                        # advance on the source time axis
        Lt[k], map[k], sign[k] = Lt, i, (-1.0 if flag else 1.0); k += 1
    if (A - te0f) > thr or rep >= 3 or flag or skip:
        acc = thr; i += 1; rep = 0               # move to the next source frame
    if i >= len(src): break
```

Consequences:

* **Pitch**: a voiced period follows `sr/F0`, limited to the range `[Ls/2, 2·Ls]` of the source period.
  F0 is sampled once per new period, at the period's start.
* **Time scale**: new periods are mapped to source time at the rate `1/ratio`. A source frame is
  emitted again while the centre of the next new period still falls inside it, and skipped when the
  centre falls after it.
  * Voiced frames are used at most **3 times**.
  * Unvoiced frames are used at most **2 times**: forward, then **time-reversed**, which avoids
    audible noise periodicity.
  * Large stretches (>3× voiced, >2× unvoiced) therefore come out **shorter** than requested.
  * For compression (`ratio < 1`) frames are skipped. The first frame is skipped if
    `0.5·Lt/ratio > Ls`.
* Unvoiced frames are never pitch-modified, only repeated, reversed or dropped.

### 6.3 Excitation builder 0x63671429 (CONFIRMED, bit-exact)

```
start[j] = Σ_{m<j} ftol(|src[m]|)                  # recomputed per period
o = 0
for k:
    j = map[k]; Ls = ftol(|src[j]|); L = ftol(Lt[k])
    g = f32(interp(o, times, amp, n))              # amplitude at the START of the new period
    seg = exc[start[j] : start[j]+Ls]
    if sign[k] == -1: out[o:o+L] = seg[L-1::-1]    # 0x63671e96 (unvoiced, Ls == L)
    elif Ls == L:     out[o:o+L] = seg
    else:             out[o:o+L] = map_period(seg, Ls, L)      # sec. 6.4
    if g != 1.0:      out[o:o+L] = f32(g * out[o:o+L])
    o += L
```

Periods are simply **concatenated**. There is no overlap-add; continuity comes from the pulse shape
and the filter memory. The amplitude is constant within each period, so it is a step-wise contour.
The engine also computes `Σ|Lt| / Σ|src|` here, but never uses it.

### 6.4 Period length change 0x6367131b (CONFIRMED, bit-exact)

```
fade[n] = f32((cos(pi*n/512) + 1) * 0.5),  n = 0..511            # inv+0x38, built by 0x63685172
y[0:L] = 0 ; m = min(Ls, L) ; step = 512 / m (double) ; y[0] = x[0] ; p = 0.5
for k in 1..m-1:
    p += step ; w = fade[ftol(p)]
    y[k]   = f32(x[k] * w + y[k])          # head copy, fading out from the period start
    y[L-k] = f32(w * x[Ls-k] + y[L-k])     # tail copy aligned to the period END, fading in
```

The order matters for rounding when the two copies overlap; the port uses the same order.

* For `L = Ls` this is an identity cross-fade.
* Shortening (`L < Ls`) cuts the middle of the period: the pulse at the start and the pre-pulse
  ramp at the end are kept, and the two are cross-faded.
* Lengthening (`L > Ls`) inserts a faded gap (zeros at the centre when `L ≥ 2·Ls`).

This is why the excitation pulse **must sit at the start of each stored period**.

**Very long periods (engine bug, CONFIRMED).** `p` ends at `0.5 + (m−1)·512/m`, which reaches 512
once `m ≥ 1024` (both lengths ≥ 1024 samples, i.e. F0 below 21.5 Hz; in general `m ≥ 2·N` for a
fade table of `N = inv+0x2c` entries). The last step(s) then read `fade[512]`, the float right
after the 2048-byte `malloc` block: heap metadata, a different value in every process. Measured
with a Sam copy two octaves down (`pitch_scale = 0.25`, stored periods up to ~1900 samples):

* the stray weight multiplies `x[m−1]` (head copy) and `x[Ls−m+1]` (tail copy). A decoded period
  longer than the 512-point FFT keeps 256 samples at each end and is zero in between, so the
  read is harmless when a period is shortened by 256 samples or more. At the voice's own pitch
  every affected period was (Ls 1700…1940 → Lt 1055…1140), and every engine run gave the same PCM;
* asked for `base/2` (`PitchSet`), periods are lengthened (`m = Ls`, the weight hits `x[1]` and
  `x[Ls−1]`): 10 engine runs gave 8 different outputs, half of them with full-scale clicks (peak
  32768).

The port (`voiceforge.ms.synth.map_period`) uses `FADE_PAST_END = 0.0` for that entry, the raised
cosine's own value at `n = 512`. It equals the engine's output on every deterministic case and on
the runs where the stray float is negligible. A voice meant for the original engine should keep
its voiced periods below 1024 samples (F0 ≥ 21.5 Hz at 22050 Hz).

---------------------------------------------------------------------------------------------------

## 7. LPC synthesis filter 0x636712d5 (CONFIRMED, bit-exact)

```
for each sample:   mem[0] = x
                   for k = order..1:  mem[0] = f32(mem[0] - a[k]*mem[k]);  mem[k] = mem[k-1]
                   y = mem[0]
```

* This is direct form, `y[n] = x[n] − Σ a_k y[n−k]`, with float32 rounding after each tap
  (accumulated from k = 20 down to 1).
* The coefficients switch abruptly at period boundaries. They belong to the source frame `map[k]`.
* The memory `synth+0x14` is shared by all periods and units; only a **silence segment** clears it.
* There is no gain normalisation of the filter. The excitation gains already include it.

---------------------------------------------------------------------------------------------------

## 8. CFG post-processing (character variants: "Whisper", hall, stadium, telephone…)

### 8.1 CFG records → flags (0x636819e6)

A `.cfg` stream (`CFG1`…`CFG7`) carries, at offset 0xB18, `int32 count` followed by records
`{uint32 type, uint32 size, data}`. The engine uses `type & 0xFFFFFF`:

| type | data | effect |
|---|---|---|
| 1 | – | `flags \|= 1`. **Whisper**: every frame takes the noise path (sec. 5.5). |
| 2 | `int32 n, float c[n]` | `flags = flags & ~4 \| 2`: FIR post-filter |
| 3 | `int32 n, float c[n]` | `flags = flags & ~2 \| 4`: IIR post-filter |
| 4 | `int32 preset` | creates the reverb object, `init(preset, sr)`, `flags \|= 8` |
| 5 | – | no-op in the back-end. In the front-end (`0x63683653` sets bit `0x100` of `prosody+0x44`; used at `0x63683883…0x636838b5`) it **flattens the pitch**: every F0 target of every phone is replaced by the voice's base pitch (`prosody+0x84`). This is the "RoboSoft" monotone. |
| 6 | `int32 n, float c[n]` | reverb in-loop FIR taps (sec. 8.3) |

The record list ends exactly at the end of the stream; the record counts below were verified. The
character name is the UTF-16 string at CFG offset 0x21C. All shipped CFG streams:

| file | CFG | name | records |
|---|---|---|---|
| sam.cfg | 1 | Sam Whisper | `0x90000001` whisper, `0x10000002` FIR [0.25, −0.5, 0.25] |
| female.cfg | 1 | Female Whisper | same as Sam |
| female.cfg | 2 / 3 / 4 | Mary in Space / in Hall / in Stadium | reverb preset 6 / 3 / 5 |
| female.cfg | 5 / 6 / 7 | RoboSoft Six / Five / Four | preset 7 + type 5 / preset 1 + type 5 / preset 2 |
| male.cfg | 1 | Male Whisper | `0x10000001` whisper, FIR [0.25, −0.5, 0.25] |
| male.cfg | 2 / 3 / 4 | RoboSoft One / Two / Three | preset 7 + type 5 / preset 1 + type 5 / preset 2 |
| male.cfg | 5 / 6 / 7 | Mike in Hall / in Stadium / in Space | preset 3 / 5 / 6 |

The FIR is a second-difference high-pass. It roughly halves the level of the (louder) whispered
signal. CFG 0 ("Normal") clears all flags. The upper byte of the record type (0x10, 0x40, 0x90) is
masked off by the back-end.

### 8.2 FIR and IIR (CONFIRMED, bit-exact)

* **FIR**: `y[n] = Σ_{k=0}^{len−1} c[k]·x[n−k]` (double accumulation in the order k = 0, len−1 … 1;
  result float32). The memory holds the last len inputs.
* **IIR**: `y[n] = c[0]·x[n] + Σ_{k≥1} c[k]·y[n−k]`. Note the **plus** sign. The memory holds past
  outputs.

Both carry their state across segments, and both run on voiced and unvoiced segments but **not on
silence**.

### 8.3 Reverb (CONFIRMED, bit-exact)

The object is 0x3C bytes, with ctor `0x6367fee8`, `init(preset, sr)` `0x6367fdf5` and
`process(buf, n)` `0x63680189`. It processes blocks of up to 1024 samples:

```
send[i] = g_send * x[i]                         # 0x6367ff1d (g_send<=0: zeros, ==1: copy)
for each line (in series, 0x63680155 -> 0x63680036):          # Schroeder all-pass, delay D
    d = buf[p] ; v = f32(d*g + send[i]) ; if |v| < 0.001: v = 0   # denormal guard
    buf[p] = v   (or, with type-6 taps: hist <- v; buf[p] = f32 Σ hist[j]*tap[j])
    send[i] = f32(d - v*g) ; p = (p+1) mod D
x[i] = clip(g_dry * x[i] + send[i], -32768, 32767)          # 0x6367ff87 (skipped if g_dry <= 0)
```

Here `D = max(2, ftol(delay_ms · f32(sr·0.001)))` and `g = 10^(dB/20)` (`0x6367fbfe`; −110 dB or
less gives 0). The presets are .rdata structs `{float send_dB, float dry_dB, short nlines, float*
delays_ms, float* gains_dB, float damp}`, selected by `0x6367fda2`:

| preset | @ | send dB | dry dB | lines: delay ms / gain dB | used by |
|---|---|---|---|---|---|
| 1 | 0x6371f0a8 | +7.0 | +9.0 | 10.0 / −0.5 | RoboSoft Five / Two (strong 100 Hz comb, "metallic") |
| 2 | 0x6371f0c8 | 0 | 0 | 10.6 / −10.498 | RoboSoft Four / Three |
| 3 | 0x6371f018 | −11 | −4 | 30.6, 20.83, 14.85, 10.98 / −2.498, −2.2533, −2.7551, −2.5828 | … in Hall |
| 4 | 0x6371f088 | −5 | −5 | 81.2, 55.3, 35.7, 21.96 / same gains | (unused) |
| 5 | 0x6371f050 | −3 | −5 | 162.4, 110.6, 71.4, 43.92 / same gains | … in Stadium |
| 6 | 0x6371f0e8 | −10 | 0 | 400.6 / −10.498 | … in Space (single long echo) |
| 7 | 0x6371f108 | +6.5 | +9.0 | 10.0 / −0.5 (damp 0.05) | RoboSoft Six / One |

**Delay jitter (correction; CONFIRMED on the real engine).** The effective delay length of every
line is `end = ftol(D · obj[0x30])`, read at `0x63680047`. `process` (0x63680189) computes, at its
start, `obj[0x30] = f32(1.0 − f32(damp) · obj[0x2c])` (`0x63680195..0x636801a8`) and, at its end
(`0x636801ff..0x63680214`, also for `n = 0` and for silences), `obj[0x2c] = f32(rand() · 2^−12)`
with MSVCRT `rand()` of the synthesis thread (seed 1, no `srand`). The original notes said that no
code writes `obj[0x2c]`; that was wrong. Only preset 7 has `damp ≠ 0` (0.05), so "RoboSoft One" and
"RoboSoft Six" get a comb delay that changes per segment between `D` and about `0.6·D`, driven by
the rand stream. `voiceforge.ms.synth.Reverb` models this with `MsvcrtRand` (one generator per
synthesizer, shared by its reverb object); with it every RoboSoft render re-renders bit-exactly.

---------------------------------------------------------------------------------------------------

## 9. Output stage

### 9.1 Scale

The synthesis floats are already on the 16-bit scale. There is no output gain. Volume enters only
through `amp` (sec. 3.2). Shipped units peak around 3k–24k at amp 1. Clipping happens at the driver
(and inside the reverb mix).

### 9.2 PCM conversion (0x63681b7e)

* **16-bit**: `fistp` with the default rounding mode, i.e. **round half to even**, keeping the low 16
  bits (`0x63671ebc`). The values are already clipped.
* **8-bit unsigned**: `((int)floor(x + 0.5) >> 8) ^ 0x80`, low byte (`0x63671eee`).

### 9.3 Rate converters (CONFIRMED, bit-exact)

The converter is chosen at voice init (`0x63681797`) from (native rate, requested rate). Each one is a
streaming polyphase FIR with up-factor L and down-factor M:

```
for each input index i (starting at H after reset):  ph += L
    while ph >= 0:  y = Σ_j work[i+j] * h[ph + j*L]  (while index < len(h)) ; ph -= M
```

Here `work` is H samples of history followed by the new block. The `H` samples of look-ahead are
kept for the next call. Reset sets `ph = −1` and `start = H` (message 8, end of utterance). The
coefficient tables are in .rdata:

| conversion | L/M | table VA, taps | H | voice field | ctor / reset / run |
|---|---|---|---|---|---|
| 22050→8000 | 4/11 (→ 8018.2 Hz) | 0x6369f210, 401 | 100 | +0x94 | 0x63678180 / 0x636781b6 / 0x636781cf |
| 11025→8000 | 8/11 (→ 8018.2 Hz) | 0x6371da38, 601 | 75 | +0x9c | 0x63677eb8 / 0x63677eee / 0x63677f07 |
| 8000→11025 | 11/8 | 0x6369f858, 401 | 37 | +0xa0 | 0x636782e4 / 0x6367831a / 0x63678333 |
| 22050→16000 | 8/11 (→ 16036 Hz) | 0x6371e3a0, 601 | 75 | +0x98 | 0x6367801c / 0x63678052 / 0x6367806b |

The rates are approximate (+0.2%). For the shipped 22050 Hz voices only the 22050→8000 and
22050→16000 converters can apply.

---------------------------------------------------------------------------------------------------

## 10. Constants

| Value | Where | Use |
|---|---|---|
| 0.02f | 0x6369e2a0 | unvoiced gain factor |
| 50.0f, ±0.5 | 0x6369e688… | noise table scale and rounding |
| 3.0517578125e-05 (2⁻¹⁵), 2π, −2.0 | 0x6369e670… | Box–Muller |
| 6.283185307179586, −2.0, −0.5 | 0x6369fea0… | LSF→LPC |
| 0.70710677f, −2.0f | 0x636a0288, 0x636a0284 | IFFT butterflies |
| π, −1.0, 0.5 | 0x636a0290… | sine and fade tables |
| −0.5 | 0x6369e288 | rounding offset in 0x636710da |
| 3.0 | 0x6369e298 | over-allocation factor for the period arrays |
| 1.5, 4.0 | 0x636a0210/18 | driver buffer sizing |
| 32767.0, −32768.0 | 0x636a0220/30 | output clip |
| 0.001f | 0x636a01d0 | ms → samples (reverb) |
| 0.05, 10.0, −110 | 0x636a01c0… | dB → linear (reverb) |
| ±0.001 | 0x636a01f8/0x636a0200 | reverb denormal guard |
| 1/65535 | 0x636a02c8 | volume |

---------------------------------------------------------------------------------------------------

## 11. Measured behaviour (shipped voices)

* Stored F0 (22050/period over all voiced frames, 5th / 50th / 95th percentile): Sam 76 / 109 /
  140 Hz, Mary 134 / 181 / 230 Hz, Mike 107 / 139 / 172 Hz. Against these ranges, the ×0.5…×2
  limit on each frame is wide enough.
* The default amplitude target `exp((e1−e2)/2)` from the Senone records (5th / 50th / 95th
  percentile, then min–max):

  | voice | 5th / 50th / 95th | min–max |
  |---|---|---|
  | Sam | 0.77 / 0.97 / 1.25 | 0.41–2.07 |
  | Mary | 0.99 / 1.34 / 1.84 | 0.49–3.72 |
  | Mike | 0.99 / 1.37 / 1.84 | 0.40–4.75 |

  Mary's crude phone strings therefore sometimes clip at 32767 (`mary_say_*.wav` from `py -I research/ms_dsp/synth.py demo`),
  exactly as the engine would clip them.
* Whisper mode raises the level, because voiced gains get applied to noise of RMS ≈ gain. Sam's
  "Whisper" CFG pairs it with the `[0.25, −0.5, 0.25]` high-pass, which roughly halves the peak.

---------------------------------------------------------------------------------------------------

## 12. Verification and tools

* `VoiceForge/research/ms_dsp/oracle/dspprobe.cpp` is a 32-bit MSVC harness (build:
  `oracle/build.bat`).
  * It `LoadLibrary`s `oracle/msttssyn_copy.dll`, a copy of the shipped DLL. DllMain only creates
    critical sections. Nothing is registered and no registry or system state is touched.
  * It calls the internal functions by VA (the image loads at its preferred base or is relocated;
    the harness rebases).
  * The Inventory is fed through a fake `IStream` (only `Read` is used).
  * Commands: `ifft`, `lsf`, `pmap`, `noise`, `decode`, `synth` (whole 0x636715e2 path, segment list,
    flags), `fir`, `iir`, `reverb` (with optional type-6 taps), `resample`.
* `py -I synth.py selftest` (or `py -I selftest.py [--quick] [--no-oracle]`) runs about 10 s:
  * IFFT, LSF→LPC (including unsorted vectors) and period mapping;
  * for each voice: noise table, byte layout of all units, the decoder on 15 units × {normal,
    whisper}, 3 random 25-segment prosody scripts (one whisper) and an edge-case script;
  * FIR, IIR, 7 reverb presets, reverb with type-6 taps and 4 rate converters.
  * **Result: 131 passed, 0 failed, all bit-exact.** Without the oracle it compares SHA-1 digests in
    `golden.json`, which were recorded from the bit-exact run.
* `py -I synth.py demo` writes the WAVs plus spectrograms to `Decompiled/research_out/ms_dsp/`:
  * crude phone strings ("Hello, this is the Microsoft voice") per voice, with ×0.7 / ×1.5 pitch,
    ×1.8 / ×0.55 rate, whisper and reverb presets 2/4/6;
  * **every shipped CFG character** rendered from the real `.cfg` streams (`*_cfgN_<name>.wav`: Sam
    Whisper, Mary in Space/Hall/Stadium, RoboSoft One–Six, Mike in Hall/Stadium/Space);
  * units 1–40 at natural prosody;
  * Sam's AltUnits greeting ("Hello, I am Merlin, your Windows assistant").
* Other commands: `info`, `unit`, `render`, `segs` (segment file → WAV/f32), `say`. API:
  `Inventory`, `decode_unit`, `lsf_to_lpc`, `halfcomplex_irfft` / `srfft.irvfft`, `fold_period`,
  `noise_table`, `pitch_marks`, `map_period`, `build_excitation`, `allpole`, `synth_request`,
  `render_segments`, `Segment`, `SynthState`, `fir_filter`, `iir_filter`, `Reverb`, `Resampler`,
  `parse_cfg`, `configure_cfg`, `senone_labels`, `say_segments`, `to_pcm16`, `write_wav`.
* `refmatch.py`: recovers the real engine's period train from a reference WAV (sec. 12.1).

### 12.1 End-to-end confirmation against real SAPI4 output

The sapi4-oracle specialist recorded real engine renders through SAPI4, in
`Decompiled/reference/sapi4oracle/ms_*`. The engine's own Visual and WordPosition notifications
give each phone's start position. **These positions are exactly the segment boundaries.**

`refmatch.py` recovers, period by period, what the real engine did. For every new period of the
real output it searches over:

* the unit (only when the current unit is used up);
* the source frame;
* reversal;
* `Lt`;
* a least-squares amplitude.

The model is `y = ring(memory) + amp·allpole(A_j, place_period(exc_j, Ls, Lt))`. The tracker starts
after the leading silence (memory 0) with noise position 0.

| reference | result |
|---|---|
| `ms_sam/hello.wav` ("Hello, …"), samples 330–14363 | units **263 (HH), 2927 (EH0), 521 (L), 2422 (OW1)**; 66 periods; every period's residual RMS is 0.26–0.31 LSB (pure int16 rounding); 13872/14033 samples int16-identical, and the rest are off by ±1 only because amp is estimated by least squares |
| `ms_mary/hello.wav`, samples 330–10475 | units **365 (HH), 2969 (EH0), 616 (L), 2567 (OW1)**; 77 periods; 9953/10145 samples identical, the same picture |
| Sam HH segment (330–2240), rendered with `synth.render_segments` using unit 263, `dur` = Senone mean 84.4981 ms, F0 97 Hz and amp `exp((e1−e2)/2)` = 1.0294244 | **1910/1910 samples int16-identical** |

Logs: `research/ms_dsp/refmatch.py` writes `refmatch_{sam,mary}_hello.txt` to `Decompiled/research_out/ms_dsp/` when run.

What this proves about the **real runtime** (CONFIRMED):

* The noise table really is the seed-1 MSVCRT `rand` table, and `noise_pos` starts at 0 in a fresh
  process. Unvoiced frames are consumed, skipped and repeated as modelled (e.g. Sam HH: source
  frames 0,1,2,4,5,6,7,8,10,11 were used, so 3 and 9 were dropped).
* The PSOLA period repetition and the `map_period` length change work as modelled. For example, OW1
  frames of 380 samples are played as periods of 228–243 samples, and each one is used twice.
* Filter memory is carried across units.
* Durations are consistent with `rate · senone_mean_dur · d`, with `d = 1` at default speed. Sam's HH is
  exact with `dur` = Senone mean, and EH0's amplitude slope ends exactly at `senone_mean_dur`.
* **Amplitude contour (front-end behaviour, observed):** each segment's amp goes linearly from the
  *previous* unit's default target (`t = 0`) to its *own* default target `exp((e1−e2)/2)` (`t = 1`),
  for example Sam EH0: 1.0294 → 1.2638, with a slope that reaches the target exactly at
  `senone_mean_dur`. The first unit after a silence is flat at its own target.
* **F0 contours** come out as smooth linear ramps per segment. Sam "Hello": 97 → 101 Hz (EH0), up
  to 115 Hz (L), then down to 85 Hz (end of OW1). Mary: 152–195 Hz.


---------------------------------------------------------------------------------------------------

## 13. Implications for creating new voices

These rules apply when the goal is new Inventory data for the original engine. A Python-only
renderer can relax them.

1. **The engine's back-end is fixed.** A new voice can change only:
   * the codebooks (LSF, set A, set B), freely, as plain floats;
   * the per-frame parameters (period, LSF indices, gain, excitation indices);
   * the Senone table (duration means, e1/e2 loudness normalisation);
   * the CFG effects (FIR/IIR coefficients, reverb presets 1–7, whisper).

   It cannot change the excitation model, the noise table (fixed by `rand`, 22050 entries), the
   fade table or the filter structure.
2. **Pitch marks**: every voiced frame must start at a glottal-closure instant. The decoded pulse is
   centred at sample 0 and its pre-pulse part wraps to the end of the period. The engine's
   length-change cross-fade (sec. 6.4) keeps the period's head and tail. A frame analysed with the
   pulse in the middle will be smeared when the pitch changes.
3. **Period range**: the engine can move each period only within ×0.5…×2 of its stored length. The
   recorded F0 should therefore cover the target F0 range of the prosody model, roughly within an
   octave.
4. **Duration range**: a frame can be repeated at most 3× (voiced) or 2× (unvoiced, the second copy
   reversed). Units must not be much shorter than one third of their longest target duration.
   Use short unvoiced frames, about one pitch period like the shipped voices (55–729 samples, median
   113–191), so that dropping and repeating stays fine-grained. Unvoiced frames must be shorter than
   the noise table (22050).
5. **No interpolation and no overlap-add**: A(z) switches per period and the filter state carries
   over. Neighbouring frames therefore need consistent LSFs and gains (pitch-synchronous analysis with
   about 2–3-period windows). At unit joins the filter keeps ringing from the previous unit, so
   level-matching units (via e1/e2 or the gains) avoids clicks.
6. **Levels**: the output is int16 directly. A gain must be chosen **closed-loop** so that
   `1/A(z)` driven by the decoded excitation reproduces the recorded waveform level. Peaks above 32767
   are clipped silently.
   * Voiced excitation RMS ≈ 0.09–0.13·gain at the codebook normalisation Σ|X|² ≈ 450 (ms-inventory
     §4.2).
   * Unvoiced excitation RMS ≈ 0.02·49.7·gain ≈ gain.
7. **Spectrum coding**: the excitation is coded per period as a 512-point spectrum, independent of
   the period length.
   * Only bins 1…255 (43 Hz…11 kHz) exist; DC is always 0.
   * Periods longer than 512 samples (F0 < 43 Hz) get a zero gap.
   * Set B accumulates from the previous voiced frame of the **same unit**. Every unit and every
     voiced run after an unvoiced frame starts with set A.
8. **Amplitude contour**: `amp` multiplies the excitation, so it is linear in the output.
   * Default segments use `exp((e1−e2)/2)`. Setting `e1 = e2` makes the units play at their stored
     level.
   * A writer can use `e1` as a common target log-energy and `e2` as each unit's measured
     log-energy. That is HYPOTHESIS-level about the original training, but it follows mechanically
     from the code.
9. **Sample rate**: keep 22050 Hz. The converters and the VcHeader assume it. Order 20 and FFT size
   512 are hard limits of stack buffers (ms-inventory §8).
10. A **Python renderer** built on `synth.py` can be used as a reference for a voice creator. Its
    output is bit-identical to the engine for any segment list, so a new Inventory can be auditioned
    exactly as the original engine will play it, before packaging it into a `.vce`.

---------------------------------------------------------------------------------------------------

## 14. Open questions / hypotheses

* The upstream prosody module (0x63686614, 0x63686905, 0x63686c7d) fills the relative durations,
  F0 targets and `rec_amp`. Its rules are not decompiled; section 15 gives the exact record ->
  segment arithmetic (from dumps) and the observed rules, which `voiceforge.ms.prosody` models.
  The meaning of e1/e2 is a hypothesis.
* ~~`damp` (preset +0x14) appears dead~~ - resolved: it scales the rand()-driven delay jitter
  (section 8.3).
* The retry path (segment longer than 1.5 × the requested buffer) is implemented from the
  disassembly but not exercised in the oracle tests.
* The real-output comparison (sec. 12.1) covers the first word of two voices. Prosody parameters
  were recovered per period, not as the original ≤5-point targets. A full sentence-level
  reproduction needs the front-end (unit choice by CART, F0 / duration / amp targets) from the
  ms-cart / prosody slices. The back-end itself is bit-exact on direct calls and
  rounding-exact on real output.


---------------------------------------------------------------------------------------------------

## 15. Segment builder 0x636871a4, reproduced from `--dump-segments` (CONFIRMED)

`sapi4render --dump-segments` logs the front end's records (one per phone; '#' word boundaries,
`\Wrd=N\` controls, `SIL` pauses) and the 0x50-byte segments the driver receives. Rebuilding the
segments from the records with the rules below reproduces **every** dumped segment (unit, float32
duration, F0 and amplitude contours): 1,200 utterances x Sam and Mary (59,360 segments each), plus
live checks on Mike and at other speeds (`tests/test_ms_prosody.py`).

* **Records are voice-independent.** Sam, Mary and Mike produce the same record names and `d`
  values for the same text; the F0 targets differ by one constant factor per voice (below).
* **Unit**: CART lookup of the record stream (`MSVoice.phones_to_units`; '#' and controls are
  boundaries, `SIL` gives unit 0, AltUnits apply). Exact.
* **Duration** (phone): `dur = f32(f32(rate · dur_mean · d) · f32(0.001))`, where `dur_mean` is the
  Senone mean (ms) of the looked-up senone (for AltUnits-forced units: the senone the tree chose)
  and `rate = f32(base_wpm / wpm)` (1.0 at the voice's base speed).
* **Duration** (`SIL`): the record's `d` is the pause in seconds; `dur = f32(d · rate)`.
* **F0 contour**: `t = [0, 1]`, `f0 = [(short)prev_target, (short)own_target]` (truncation); the
  first phone after a `SIL` is flat at its own target. A `SIL` segment carries the previous values
  (ignored by the back end).
* **Amplitude contour**: `amp = [prev_default, own_default]` with
  `default = f32(sqrt(f32(exp(e1 − e2))))` of the senone record, times `volume/65535`; flat after a
  `SIL`.

### 15.1 Front-end prosody rules observed in the dumps (modelled, not decompiled)

* **Pauses** (`SIL d`): utterance start 0.015 s; sentence end 0.015 + 0.36 s; `,` `;` `:` 0.15 s;
  inside a phrase the engine inserts 0.001 / 0.01 / 0.02 s breaks (its own phrasing, not
  punctuation). After **any** pause an extra 0.015 s `SIL` precedes a vowel-initial word.
* **Duration factors** `d`: 1.0, except the final rhyme (last vowel to the end of the word) before a
  0.15 s pause (1.2) or before the end of a sentence (1.3). No other values occur in 92k records.
* **Pitch scale**: the F0 targets are designed on a 100 Hz scale and multiplied by
  `2^(ceil(48·log2(base_hz/100))/48)` (quarter-semitone steps, rounded up): Mary (169 Hz) x1.706255,
  Mike (113 Hz) x1.138789, Sam at 150 / 60 Hz x1.52010 / x0.60325.
* **Monotone** (CFG type 5): every F0 target is the variant's base pitch (e.g. RoboSoft One 75 Hz).
* **Speed**: for wpm >= 2/3 of the base speed `rate = base/wpm` and every `SIL` scales with it. Below
  that (measured on Sam) the phone stretch grows only as `2.75 − 1.875·x` (x = wpm/base, at most
  2.0 at x = 0.4) and every word junction gets an extra pause `≈ 11/30 · (1/x − stretch)` s.
* **Context pronunciation**: "the" before a vowel-initial word is `DH IY1`.

## 16. Package mapping (VoiceForge)

| engine | package |
|---|---|
| back end 0x636715e2 + driver 0x63681cb2 + CFG effects | `voiceforge.ms.synth.Synthesizer(voice, variant=None, out_rate=None, seed=1)` `.render(segs)` / `.render_pcm(segs)` / `.render_engine_dump(dump)` |
| segment record S | `voiceforge.ms.synth.Segment(unit, dur, t, f0, amp, name)` (`pack()` / `unpack()` = the 0x50 bytes) |
| reverb (+ jitter), FIR, IIR, rate converters | `synth.Reverb`, `synth._fir`, `synth._iir`, `synth.Resampler` |
| segment builder 0x636871a4 | `voiceforge.ms.prosody.segments_from_records(voice, records, rate, volume)` (exact) |
| front-end prosody | `voiceforge.ms.prosody.plan(voice, words, rate, pitch, volume, variant)` (calibrated model) |
| front-end text analysis | `voiceforge.ms.frontend.text_to_phones(text)` (engine-derived lexicon + trained letter-to-sound) |
| whole engine | `voiceforge.ms.pipeline.speak(voice, text, engine='engine'/'hybrid'/'python')` |
