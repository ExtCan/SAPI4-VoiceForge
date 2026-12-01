# MS SAPI 4 voice: `PhoneFile`, `TreeImage` (CART), `Senone`, `AltUnits`

Engine: `msttssyn.dll` 4.0.4.2512 (image base `0x63670000`, `.\libsrc\cart.cpp`). These four streams
turn a phone sequence into Inventory unit numbers. Addresses are VAs in that DLL.

VoiceForge module: `voiceforge.ms.cart` (tests: `tests/test_ms_cart.py`). Curated from
`Decompiled/notes/ms-cart.md` with the review corrections folded in (marked **[review]**).

## 0. Evidence

| Claim | Verification |
|---|---|
| Parse/serialise of all four streams | byte-identical on all 3 voices; the JSON round trip (dump -> compile) is byte-identical too |
| `Tree_Lookup` re-implementation | exhaustive comparison with the real `0x63674184` over every (phone, left, right, word position): Sam 562,432 + Mary 780,448 + Mike 780,448 lookups, **0 mismatches** (`test_exhaustive_engine_oracle`) |
| Phones -> units pipeline | the engine's own `0x636876b2`, `0x63687751`, `0x63686614` on 3 x 415 phrases: 17,752 segments, phone / senone / forced unit / final unit all identical (`test_pipeline_engine_oracle`) |
| Writer correctness, incl. unused features | 7 tool-written stream sets (trivial tree, symbolic questions, flags 2, flags 3, STATEID, every AltUnits opcode, a fully authored 56-phone voice) loaded by the real engine: 0 mismatches (`test_synthetic_engine_oracle`) |
| Whole voices | clones re-serialised by VoiceForge render PCM-identical in the real engine (`tests/test_ms_voice.py`) |

---------------------------------------------------------------------------------------------------

## 1. Pipeline

```
front end -> records[] (100 bytes; name @0: phone name, '#' = word boundary, '\' = control)
  0x63687974  per-utterance driver
   |- 0x636876b2  name rewrite in place: DX->T, AW0->AW1, AY0->AY1, EY0->EY1, OY0->OY1 (all voices)
   |- 0x63687751  segments: phone id (0x6367fb1e), left/right context, word position,
   |              senone = Tree_Lookup(tree, phone, left, right, wp, 0)    (0x63674184)
   |- 0x63686614  AltUnits: match (0x63685c20), choose (0x636882fc), apply (0x63685d72)
   |- 0x636871a4  0x50-byte synthesis segments (ms-dsp):
                  unit = SIL ? 0 : forced > nUnits ? forced : offsets[p] - nBase + senone + 1
                  dur  = rate * Senone[p][senone].dur_mean * factor / 1000      (s)
                  amp  = sqrt(exp(Senone.e1 - Senone.e2))
```

## 2. Code map

| VA | What |
|---|---|
| `0x63685471` | voice loader: VcHeader (0x8F8 bytes), PhoneFile, TreeImage, Senone, AltUnits |
| `0x6368551c` | `VcHeader.GUID == {11825730-...}` (FMT_V1B) selects the v2 tree loader `0x636727fd` / lookup `0x6367233c`; every other format uses this binary v1 image (`0x636732fa`, `0x63674184`) |
| `0x6367f73d` | `PhoneTable_Load(IStorage*, name, PhoneTable**)` |
| `0x6367f9d0` / `0x6367fa1d` | add phone entry / split `BASE(LEFT,RIGHT)POS` names |
| `0x6367fb1e` / `0x6367fb43` | name -> id (hash table, **case-sensitive**, -1 if absent) / id -> name |
| `0x636732fa` -> `0x63673312` | `TreeImage_Load` |
| `0x63673dc2` | feature-set reader |
| `0x63674184` | `int Tree_Lookup(Tree*, phone, left, right, wp, state)` |
| `0x63685608..0x63685698` | Senone reader |
| `0x63685b25` / `0x6368587f` / `0x63685847` | AltUnits open / parse / context-list reader |
| `0x636876b2` / `0x63687751` / `0x63686614` | rewrites / segment builder / AltUnits driver |
| `0x63685c20`, `0x636882fc`, `0x63685d72` | AltUnits matcher / chooser / application |
| `0x636871a4` | synthesis segments; unit numbering at `0x636874b1..0x63687503` |
| `0x63687ffd` | `MeanDuration(left, centre, right, wp)` (no static caller) |

---------------------------------------------------------------------------------------------------

## 3. `PhoneFile` (ASCII text)

One line per entry: `NAME <type> <nstates> <base> <id>\r\n`. Sam: 52 lines, 1456 bytes; Mary = Mike:
58 lines, 1856 bytes.

Loader (`0x6367f73d`): `Stat`, `malloc(size+1)`, read, NUL-terminate; the **line count is the number
of `\r`**; each line `sscanf("%s%d%d%d%d\n")`, then skip to the next `\r` + 2. **Every line ends with
CRLF, including the last.** Whitespace between fields is free. Then `add(name, id, base, type, n)`
with `n = (type == -2) ? nstates : 1`.

| Col | Field | Engine use |
|---|---|---|
| 1 | name | phone symbol (case-sensitive) |
| 2 | type | **0 = base phone**, counted in `tbl+0x28` = **nBase** (the phone count of trees, Senone, AltUnits). `-2` = multi-state phone expanded into `NAME(1)..NAME(n-1)`. **Writers must never use type -2** **[review]**. |
| 3 | nstates | ignored unless type == -2 (stock: 0 consonants/silence, 1 vowels, 2 diphthongs) |
| 4 | base | base phone id (byte); == id for a base phone |
| 5 | id | array index; **ids are 0..n-1 in line order** |

Layout: Sam pads names to 17 columns with numbers right-aligned to columns 18/20/23/26; Mary/Mike
14 columns and 15/20/25/30. VoiceForge stores the column layout and regenerates every line from
the fields (all stock lines are reproduced exactly).

Phone sets: Sam has `+NOISE+`, 25 consonants, `SIL`, 15 stressed `xx1` and 11 unstressed `xx0`
vowels (no `AW0 AY0 EY0 OY0`); Mary/Mike add `AW0 AY0 EY0 OY0 SILb SILe`.

Required: **`SIL` must exist** (TreeImage stores its index). Names starting with `+` or whose first
three letters are `SIL` (any case) become the SIL context in lookups. An optional `#` phone enables
"right context = word boundary". Names <= 7 characters (Senone `char[8]`), no blanks.

## 4. `TreeImage` (binary, **big-endian**)

Sam 113,335 bytes; Mary = Mike 112,978 bytes. Every int16/int32 is byte-swapped; no padding;
strings NUL-terminated 8-bit.

### 4.1 Layout

| # | Field | Type | Notes |
|---|---|---|---|
| 1 | `size` or `-flags` | i32 | negative: `flags = -value`, the next i32 is `size`. 0: no feature set, every lookup returns -1. |
| 1a | `size` | i32 | the loader callocs `size+8`; needs `>= 0x2c + 8 nF + 4 nW nF + len(path)+1 + sum(len(name)+1) - 8` (+ `4 nState` in STATEID mode). Sam 1707 (exact), Mary/Mike 1720. |
| 2 | `nW` | i32 | 32-bit words per mask (2) |
| 3 | `path` | cstr | training feature file (informational) |
| 4 | `nF` | i32 | feature classes (71) |
| 5 | `wb[5]` | i32 x 5 | WDBNDRY_B/E/S/EorS/WWT feature ids (the loader adds 400; unused by v1) |
| 6 | features x nF | `{cstr name; u32 mask[nW]}` | phone classes (bit layout 4.4) |
| 7 | (flags&2) `nPh` + names | | own phone list (else nPh = nBase) |
| 8 | (flags&2) `map[nBase]` | i8 | PhoneFile id -> image phone |
| 9 | `tree_dir`, `tree_ext` | cstr x 2 | informational (only with a feature set) |
| 10 | `nPF` | i32 | **must equal PhoneFile nBase** (else E_FAIL) |
| 11 | `ntrees[nPh]` | u8 | trees (HMM states) per phone; all 1 in stock data |
| 12 | `offsets[nPh+1]` | i32 | cumulative senone ids; `offsets[0] = nPh`; phone p owns `offsets[p] .. offsets[p+1]-1` |
| 13 | `nUnits` | i32 | total senones (3333); AltUnits forced units count only if > this |
| 14 | `hdr_0c` | i32 | = nUnits (no v1 reader) |
| 15 | `noWordPos` | i32 | nonzero: word position forced to I |
| 16 | `silIndex` | i32 | **must equal `PhoneFile.index("SIL")`** (else E_FAIL) |
| 17 | `hashIndex` | i32 | **must equal `PhoneFile.index("#")` or -1** (else E_FAIL) |
| 18 | `nQ` | i32 | question rows (Sam 3324, Mary/Mike 3288) |
| 19 | rows x nQ | u32 x rowLen | `rowLen = 2nW + (flags&2 ? nW : 0) + (flags&1 ? 2nW : 0)` |
| 20 | `nNodes`, `nShorts` | i32 x 2 | buffer sizes for nodes and question lists. **They only have to be >= the real totals** **[review: a reviewer bumped both by 100 in Sam's image and the real engine's lookups stayed identical; the original note said "exact"]**. Stock: Sam 6616/9386, Mary/Mike 6612/9479. |
| 21 | trees | | per image phone, `ntrees[p]` trees (1 in STATEID mode): `{i16 nNodes; i16 nLeaves; nNodes x node}` |
| 21a | node | `i16 yes, i16 no, i16 extra` | if `yes >= 0`, followed by `u16 q..., 0xFFFF` |

Nothing follows the last node.

### 4.2 Trees and nodes

* Node 0 is the root; child indices are local to the tree.
* **Internal** (`yes >= 0`): the question list is a **disjunction**: any matching row -> `node[yes]`,
  else `node[no]`. `extra = -1` (ignored).
* **Leaf** (`yes < 0`): value `no` = 0-based **local senone index** within the phone (`extra == no`).
* `nLeaves` (= `offsets[p+1]-offsets[p]`) is informational; the loader sizes Senone tables from
  `offsets`.
* An empty tree (`nNodes = 0`) makes the lookup return -1: `+NOISE+`, `SIL` (and `SILb`, `SILe` in
  Mary/Mike).
* Limits: node pool offset u16 -> **sum(question list lengths + 1) <= 65535**; <= 32767 nodes per
  tree; row indices u16 (`0xFFFF` terminates).

### 4.3 In-memory tree object (0x64 bytes)

`+00` feature block, `+04` PhoneTable*, `+08` nUnits, `+0c` hdr_0c, `+10` sum(ntrees), `+14`
noWordPos, `+18` SIL, `+1c` `#`, `+20` flags, `+2c` nPh, `+30` offsets, `+34` names, `+38` ntrees,
`+3c` trees in file, `+40` map, `+44`/`+48` tree_dir/ext, `+4c` per-phone slots
`{i16 nNodes, i16 nLeaves, node* first}`, `+50` nQ, `+54` rows, `+58` rowLen, `+5c` nodes
`{u16 poolOff, i16 yes, i16 no, i16 extra}`, `+60` u16 pool.

### 4.4 Mask bits

A mask is nW 32-bit words (each stored big-endian); word w holds bits 32w..32w+31.

| Bits | Meaning |
|---|---|
| 0..3 | word position: **1 = B** (word-initial), **2 = E** (word-final), **4 = S** (single-phone word), **8 = I** (internal) |
| 4 .. 4+nState-1 | state ids (STATEID mode) |
| p + nState + 4 | PhoneFile phone id p (`+NOISE+` = bit 4, ..., `SIL` (18) = bit 22) |

A row is `[L-block: WP bits + left-phone set][R-block: right-phone set]` (+ `[C-block]` with
flags&2, + 2 ignored blocks with flags&1). **A row is a conjunction:** `wp ⊆ row.WP and left ∈ L and
right ∈ R [and centre ∈ C]`. VoiceForge prints rows as e.g. `WP in {B,S,I} & L=RETRO & R=!STRESS1`
using the 71 feature classes.

### 4.5 Lookup `0x63674184` [C, exhaustive oracle]

```
n = PhoneTable.nBase
if not (0<=phone<n and 0<=left<n and 0<=right<n): return -2
tp = map[phone]                       (identity unless flags&2)
if not (0 <= state < ntrees[tp]): return -2
slot = trees[tp][state]               (STATEID mode: slot 0)
if slot.nNodes == 0: return -1
wpm = {'b','B':1, 'e','E':2, 's','S':4, 0:8}[wp]   (else return -2)
if noWordPos: wpm = 8
if name(left)[0]=='+'  or strnicmp(name(left),"SIL",3)==0:  left  = silIndex
if name(right)[0]=='+' or strnicmp(name(right),"SIL",3)==0: right = silIndex
elif hashIndex >= 0 and wpm in (2,4):                        right = hashIndex
lb = left+nState+4;  rb = right+nState+4;  cb = phone+nState+4
if nState: wpm |= 1 << (state+4)
node = slot.first
while node.yes >= 0:
    nxt = node.no
    for q in node.questions:
        r = rows[q]
        if (wpm & r[0]) == wpm and r[lb>>5] & bit(lb) and r[nW+(rb>>5)] & bit(rb)
           and (not flags&2 or r[2nW+(cb>>5)] & bit(cb)):
            nxt = node.yes; break
    node = slot.first[nxt]
return node.no
```

### 4.6 Segment contexts (`0x63687751`) [C]

* Records starting with `#` or `\` are boundaries, not segments.
* **left** = previous segment's phone (SIL for the first); **right** = next segment's phone (SIL for
  the last).
* **wp**: `begin` is set by a boundary since the previous phone (not at utterance start); `end` =
  the next record is a boundary; `s` = both, `b`, `e`, else internal.
* Before this, `DX->T, AW0->AW1, AY0->AY1, EY0->EY1, OY0->OY1` for every voice (so the AW0/AY0/EY0/OY0
  units of Mary and Mike are reachable only through AltUnits).
* Unknown names get id -1 and the lookup returns -2.

### 4.7 Unit numbering (`0x636874b1..0x63687503`) [C]

```
if phone == SIL:             unit = 0                     (only the exact SIL id)
elif (int16)forced > nUnits: unit = forced                (AltUnits)
else:                        unit = (u16)(offsets[phone] - nBase + senone + 1)
```

Units are 1-based, ordered by phone (PhoneFile order) then local senone: Senone record k is unit
k+1. Quirk: tree-less phones get senone -1 and therefore unit `offsets[p] - nBase` (unit 0 for
`+NOISE+`, unit 3333 for SILb/SILe in Mary/Mike).

**Tree-less phones and the front end** **[review]**: every phone the front end can emit, other
than exactly `SIL`, needs a tree with at least one leaf and Senone records. A tree-less phone gets
senone -1, and the duration/energy lookup `Senone[p][-1]` reads outside the (empty) table: the
engine crashes. The front-end phone set is Sam's base phone set without `+NOISE+`
(`cart.FRONTEND_PHONES`: 25 consonants, SIL, 15 `xx1`, 11 `xx0`); `MSVoice.validate()` reports a
missing or tree-less one as an error. Silence-like extras (`SILb`, `SILe`, `+NOISE+`) are never
emitted, which is why the stock voices may leave them tree-less.

### 4.8 Flags and options [C]

* `flags & 2`: own phone list and map; rows gain a centre mask (tested with the PhoneFile id).
* `flags & 1`: 2 more masks per row, ignored by v1.
* `#` phone: with `hashIndex` = its id, word-final / single-phone segments see `right = #`.

### 4.9 STATEID mode

Any feature named `STATEID<k>` enables it: `nState = max(ntrees)`, state bits 4..4+nState-1, phone
bits shift up by nState, one tree per phone shared by all states, `k < nState`. The loader shifts
every feature string by `4 nState` bytes, so `size` must leave that room (an exact size corrupted the
heap: 0xC0000374).

### 4.10 Stock facts

| | Sam | Mary = Mike |
|---|---|---|
| nBase | 52 | 58 |
| trees with nodes | 50 | 54 |
| rows | 3324 | 3288 |
| nodes / shorts | 6616 / 9386 | 6612 / 9479 |
| senones = leaves = nUnits | 3333 | 3333 |
| AltUnits | yes | no |

v2 trees (FMT_V1B header) are not decoded; new voices use v1 (any other format GUID).

---------------------------------------------------------------------------------------------------

## 5. `Senone` (little-endian, 93,328 bytes in all three voices)

```
int32 count                                       (3333)
count x { char phone[8] (NUL-padded); int32 index (1-based within the phone);
          float32 dur_mean; float32 dur_sd; float32 e1; float32 e2 }     (28 bytes)
```

* Records in PhoneFile order, indices 1..K for each phone with a tree.
* Loader: `p = index(phone)`, entry `table[p] + (index-1)*16` = `{dur_mean, dur_sd, e1,
  exp(e1-e2)}`; table size per phone = `offsets[p+1]-offsets[p]`. An index outside 1..K writes out of
  bounds (unchecked).

| Field | Use | Unit |
|---|---|---|
| `dur_mean` | `dur_s = rate * dur_mean * d / 1000` for `0 < d <= 5`, `(d-5) dur_mean/1000` for `d > 5`, `-d/1000` for `d < 0` (ms-dsp) | **ms** [C] |
| `dur_sd` | stored, never read | ms [H] |
| `e1`, `e2` | default point amplitude `sqrt(exp(e1 - e2))` | ln mean-square of the cluster target (e1) and of the stored unit (e2) [H] |

## 6. `AltUnits` (Sam only, 328 bytes, little-endian)

```
int32 size                                       (bytes that follow)
for each base phone p in 0..nBase-1:             (keyed by the FIRST phone of the pattern)
    int32 n
    n x entry {
        char  pattern[]  NUL        phone ids as bytes (phone 0 cannot appear)
        u8    flags                 bit0 first pattern phone gets a unit, bit1 last one does,
                                    bit2 left list present, bit3 right list present
        [flags&4: u8 c; u16 left[c]]
        [flags&8: u8 c; u16 right[c]]
        i16   nUnits; u16 code[nUnits]
        char  repl[] NUL            replacement phone ids, consumed by 0xC000/0x8000 codes
    }
```

Global entry ids are 1-based in stream order.

**Matching** (`0x63686614`, `0x63685c20`): segment phone ids form a byte string; for every start
position and every entry of that phone's block, the pattern must be a prefix. With flags&0xC both
lists must contain the tested value (an absent list never matches); the engine tests
`forced[2 pos]` and `forced[2 pos + len]` (an indexing bug, reproduced). A match covers positions
`pos+lo .. pos+hi-1` with `lo = flags&1 ? 0 : 1`, `hi = flags&2 ? len : len-1`.

**Choice** (`0x636882fc`): a degenerate Viterbi; the **first candidate recorded at each position**
wins.

**Apply** (`0x63685d72`):

| Code bits | Effect |
|---|---|
| `0x0000` | `forced[s] = code & 0x1FFF` |
| `0xC000` | replace the segment's phone by `repl[ri++]`; forced = code & 0x1FFF |
| `0x8000` | insert a segment **before** s with phone `repl[ri++]` (duration factor 1.0, 0.1 for SIL) |
| `0x4000` | delete s (two phones -> one unit); the next segment gets the forced unit |
| `0x2000` | delete s and s+1 (three phones -> one unit) |
| past the codes | like 0x4000 with the over-read bytes of the blob |

After a change the segment and its neighbours are looked up again (word positions from the
unshifted boundary flags); only the senone changes, the forced unit stays. **Unit ids are 13-bit
(<= 8191) and override the tree only when > nUnits** **[review]**; code 0 keeps the tree senone. A
forced unit replaces only the audio: duration and amplitude still come from the tree's senone.

Sam's entries: (1) `HH EH0 L OW1 SIL AY1 AE1 M M ER1 L IH0 N SIL Y AO1 R W IH1 N D OW0 Z AH0 S IH1
S T AH0 N T` ("Hello, I am Merlin, your Windows assistant"), flags 3, 31 codes, units 3334-3362 (0
at the SILs); `0xCD07` and `0xCD19` substitute EH0 -> AW1 and OW0 -> EY1. (2) `M ER1 L IH0 N`,
flags 0: ER1, L, IH0 -> 3363, 3364, 3365.

---------------------------------------------------------------------------------------------------

## 7. Writing these streams (`cart` builders, `validate()`)

1. **PhoneFile**: `NAME 0 x id id\r\n` per phone, ids 0..n-1, CRLF everywhere, `SIL` present, no
   type -2. With nW = 2 at most 60 phones fit; use nW = 3 for more. nBase <= 150 (voice object
   limit); ids fit a byte; keep `+NOISE+` (never matched) at id 0. Include every front-end phone.
2. **TreeImage**: any disjunctive conjunction rows work. Leaves 0..K-1 per phone, `offsets`,
   `nUnits = hdr_0c = total senones`, `silIndex`, `hashIndex`, `nPF`, node/short totals >= the real
   ones, `size` large enough. No CART training needed: `build_decision_list_tree(pf, rules)` with
   rules like `{"T": [{"wp": ["E","S"], "right": ["SIL"]}, {"left": ["VOWEL"], "right": ["VOWEL"]},
   {}]}` (last rule = default); `build_trivial_tree(pf)` gives one context-free unit per phone.
   Feature names come from a template image, re-encoded by phone name.
3. **Senone**: one record per leaf `(phone, local+1, dur_mean_ms, dur_sd, e1, e2)`; `e1 = e2` for
   gain 1 (`build_senones`). `dur_mean` should be the unit's natural length in ms. **[review 2]**
   A negative `dur_mean` (-1, -50) and a huge one (1e7 ms) crash the engine (0xC0000005); 0 is
   rendered (the segment is skipped) and 3e6 ms still renders. `MSVoice.validate()` makes
   `dur_mean < 0` and `dur_mean > 60000` errors and 0 a warning.
4. **Inventory**: unit `offsets[p] - nBase + local + 1` holds phone p leaf `local` (`unit_map`).
   **[review 2]** Every such unit must lie in 1..Inventory units: shifting all `offsets` by +200
   keeps the senone count (`nUnits`) right but sends units past the Inventory and the engine
   crashes; `offsets[0]` below nBase gives units <= 0. Both are validation errors
   (`TreeImage.unit_range`).
5. **AltUnits** (optional): avoid patterns that can repeat back to back; one code per covered
   position; enough `repl` phones; context lists are effectively unusable. Phone id 0 can never
   appear in a pattern or a replacement list (both are NUL-terminated): `validate()` reports it and
   the writer refuses it **[review 2]**.
6. **Trees must be loop-free** **[review 2]**: `Tree_Lookup` walks until it reaches a leaf, so a
   node that leads back to itself or an ancestor hangs the engine (verified: a render timed out).
   `TreeImage.validate()` reports cycles (`find_cycle`); `lookup` / `lookup_table` raise
   `FormatError` instead of looping. The image must also have exactly `nPF` `ntrees` entries
   (the loader reads that many).
7. Use any VcHeader format GUID except FMT_V1B.

## 8. VoiceForge API

`PhoneFile`/`PhoneEntry`, `SenoneTable`/`SenoneRecord`, `TreeImage` (+`FeatureSet`, `Feature`,
`Tree`, `Node`; `lookup`, `lookup_table`, `validate`, `describe_row`, `dump_text`, `to_json`,
`from_json`, `compile_row`), `AltUnits`/`AltEntry`; module functions `lookup`, `unit_id`,
`unit_number`, `unit_map`, `rewrite_names`, `phones_to_units`, `build_phonefile`,
`build_decision_list_tree`, `build_trivial_tree`, `build_senones`; constants `FRONTEND_PHONES`,
`ENGINE_NAME_REWRITES`, `ARPABET_SET`.

## 9. Open questions

* `dur_sd` and the exact meaning of `e1`/`e2` [H]; `hdr_0c` has no v1 reader.
* The v2 tree format (`0x63672880` / `0x6367233c`) is not decoded.
* `0x63687ffd` and `0x636867d3` have no static callers.
