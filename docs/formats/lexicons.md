# Pronunciation dictionaries (user lexicons) of the three engines

This file covers how Sam/Mary/Mike (and every Microsoft voice VoiceForge makes), L&H TruVoice and L&H TTS3000
store the words a user teaches them, and how VoiceForge reads and changes those words without breaking anything.
The code is `voiceforge/lexicon/` (API: `voiceforge.lexicon`, CLI: `python -m voiceforge.lexicon`) and the
`lex` / `stat` commands of `tools/sapi4render` 1.2.

Tags: **[V]** verified on this PC with the original engine; **[C]** read from the code (addresses given);
**[I]** inferred.

## 0. Summary

| | Microsoft (msttssyn.dll 4.0.4.2512) | L&H TruVoice (tv_enua.dll 6.0.0.10) | L&H TTS3000 (lhsapi30.dll) |
|---|---|---|---|
| Where | `<engine folder>\Lex\<user name>.lex` | `english.dic`: path in `HKCU\Software\L&H\TruVoice\TextToSpeech\Dictionary` `ENGLISH`, else next to tv_enua.dll | nowhere permanent: per-instance `%WINDIR%\LHSP\U<n>.DCB`, deleted right after loading |
| On this PC | `C:\Program Files (x86)\Common Files\microsoft shared\SpeechEngines\TTS\Lex\<user>.lex` (absent) | `C:\WINDOWS\lhsp\tv\english.dic` (absent; HKCU value unset) | permanent dictionaries only via `HKLM\SOFTWARE\L&H\TTS\V6.0\SAPI\USERDICT` (unset) |
| Format | text: header + `WORD<TAB>ARPABET \r\n`, sorted | binary-ish: `WORD\0PRON\0` pairs, TruVoice phoneme letters | compiled `.dcb` (not decoded) |
| Scope | per Windows user name, in a per-machine folder | per machine by default; per user when the HKCU value names a file | per engine instance |
| Read | once, when the first engine instance starts | once, when the first engine instance starts | at every engine start (registered dictionaries) |
| Written by the engine | when the last instance is released, if words changed | when the lexicon interface is released, if words changed (asks first) | never |
| Folder virtualized for MS Agent (UAC) | **no** [V] | **yes** [V] | n/a |
| Admin rights to change what MS Agent reads | **yes** | no (per-user registry value) | yes (HKLM registration) |
| How VoiceForge changes it | edits a staged copy; `install_script('microsoft')` writes a .cmd an administrator runs | edits its own `english.dic`; `install_script('truvoice')` writes a per-user .cmd setting the HKCU value | keeps its own list, applies it through `ILexPronounce` in its renders |

## 1. Microsoft engine (msttssyn.dll)

### 1.1 Location [C][V]
* The folder is the engine DLL's own folder: `0x6367e6d7` calls `GetModuleFileNameA(hInst)` and cuts at the last
  backslash (the same routine finds the `.vce` voices, so `sapi4render --voice-dir DIR` also moves the lexicon
  to `DIR\Lex`).
* The file name comes from `GetUserNameA` (ANSI, so a user name outside the ANSI code page gives a `?` name).
* Load: `0x636751e0` (`sprintf("%s\\Lex\\%s.lex")`, `CreateFileA(GENERIC_READ, OPEN_EXISTING)`); a missing file
  or folder (errors 2/3) is an empty lexicon. It runs when the first engine instance creates the user-lexicon
  object (`0x6367518a`, global reference count `0x63738514`).
* Save: `0x6367561a`, called from the release routine `0x636755aa` when the reference count reaches 0 and the
  dirty flag (`+0x0c`) is set: `CreateDirectoryA("<folder>\\Lex")` (ERROR_ALREADY_EXISTS accepted), then
  `CreateFileA(CREATE_ALWAYS)` and one `WriteFile`. Errors are returned to nobody: a failed save is silent.
* No registry is read. `delttsul.exe` (copied to `%WINDIR%` by the voice installers and run by their
  uninstall section) reads `HKLM\Software\Microsoft\MSTTS\InstallDir`, deletes every file in `<InstallDir>\Lex`
  (`FindFirstFileA("%s\\*.*")` + `DeleteFileA`) and removes the folder: uninstalling a Microsoft voice deletes
  every user's words.

### 1.2 Format [C][V]
```
[MSTTSUSERLEXVER100]\r\n
VOICEFORGE\tV OY1 S F AO0 R D ZH \r\n
ZORBLY\tZ AO1 R B L IY0 \r\n
```
* ASCII, CRLF. The entry count is the number of CRs minus one (`strchr(..., '\r')` loop).
* Word: letters and `- ' .` only (`0x636750ad`: `isalpha` or `strchr("-'.")`). The engine writes upper case.
* Words must be in strictly increasing `_stricmp` order (no duplicates, case-insensitive).
* Pronunciation: ARPAbet tokens separated by spaces, the engine writes a trailing space. Converted for checking
  by `0x63674af3` (`AH0` -> `ax`, `NG` -> `nx`, `X1` -> `1x`, digit `0`/`1` stripped, lower case) and
  `0x63674bf7` / `0x6367456e`.
* **One bad line makes the engine ignore the whole file** (`0x636754dc` frees all entries, returns E_FAIL).
  Tested by loading variants and asking `ILexPronounce2::GetFrom(2, ...)` for a good word in the same file [V]:

  | rejected (whole file ignored) | loaded |
  |---|---|
  | digit in a word (`QB2B`) | lower-case word or phones |
  | stress digit on a consonant (`B1`) | double space between phones |
  | unknown phone (`QQ`) | no trailing space |
  | duplicate or out-of-order word | vowel without stress digit |
  | line ending in LF only | `AX`, `DX` phones; empty pronunciation |
  | stress 2 after `B IY2`, `AE2 B`, and `B <V>2` for all 15 vowels | `Z IY2 B R AH0` (stress 2 inside a longer word) |

  VoiceForge writes only the CMU 39 phones with stress 0/1 (`ms.serialize`), maps 2 to 0, and
  `lexicon.problems()` / `repair()` find and fix the rest.
* **Words the engine stores but does not speak** [V] (measured with the segment dump of `say <word> now`; the
  file still loads, so these are warnings, `lexicon.word_warnings()` / `ms.word_warnings()`, not problems):
  * words longer than 593 letters: 593 random letters are spoken with the user's pronunciation, 594 and more
    are spelled out or dropped (`ms.MAX_SPOKEN_WORD`);
  * a word that *starts* with 10 or more copies of one letter as written in the text (`CCCCCCCCCC`,
    `CCCCCCCCCCCD`): the front end skips it. 9 copies work, and so do `DCCCCCCCCCCC`, `ACCCCCCCCCCD` and
    `ccccCCCCCC`; tried with C, Z and B.

  `lexicon.test()` also compares the phones the engine actually said with every saved word that occurs in the
  text and warns when one was not used (no false alarms in 7 test sentences with 10 saved words, including
  `the`, `a`, `Dr.` and `co-op`).

### 1.3 `ILexPronounce` / `ILexPronounce2` [C][V]
Vtables: ILexPronounceW `0x636a00b8` (Add `0x6367cdc9`, Get `0x6367ceec`, Remove `0x6367cf3f`), ILexPronounce2W
`0x636a0100`. Behaviour measured with `sapi4render lex`:
* `Add` takes `CHARSET_IPAPHONETIC` only (else E_INVALIDARG, `0x636844c5`). The W wrapper converts IPA with
  the table at `0x6369e5e0` -> `0x6369e498` (single symbols: ɔ ɑ æ ɪ i ʊ u ɛ ɚ ʌ ə e o p b t d ɾ k g f v s z θ ð ʃ
  ʒ l ɹ j w h m n ŋ ʤ ʧ ɫ, stress ˈ ˌ, diphthongs ɑɪ ɑʊ ɔɪ). `e` is EY, `o` is OW, `ɾ` becomes T, `dʒ` becomes
  `D ZH`; `aɪ`, `oʊ`'s ʊ, `ː`, `ʔ`, `ɝ`, `ɜ` are rejected (LEXERR_INVALIDPRONCHAR 0x80040805). Separators
  (`- . _ space`) become empty tokens. A bad word gives LEXERR_INVALIDTEXTCHAR 0x80040801.
* `Add` of a word already in the lexicon returns 0x00040806 (a success code) and does **not** replace it.
* `Get` returns IPA for **any** word: the user lexicon, else the built-in dictionary / letter-to-sound rules
  (`hello` -> `hɛlˈo`). Other charsets: E_INVALIDARG. `Remove` of an unknown word: LEXERR_NOTINLEX 0x80040803.
* `ILexPronounce2::QueryLexicons`: engine 2, user 10. `GetFrom(2)` = user lexicon only, `GetFrom(8)` = built-in
  pronunciation, `GetFrom(1)` = LEXERR_INVALIDLEX 0x80040809. POS and engine-info arguments are ignored.

### 1.4 Windows 11 and MS Agent [V]
The MS Agent server (`AgentSvr.exe`), `delttsul.exe` and `sapi4render` are 32-bit programs without a UAC
manifest, so they run with file virtualization (`TokenVirtualizationEnabled` = 1 in their process token). But
`C:\Program Files (x86)\Common Files\microsoft shared` and everything below it, including `SpeechEngines\TTS`,
is **not virtualized** on this PC (Windows 11 build 26200): a write from such a program fails with
ERROR_ACCESS_DENIED and reads ignore `%LOCALAPPDATA%\VirtualStore`, while `C:\Program Files (x86)` and
`...\Common Files` themselves are virtualized. `C:\Windows\msagent` is not virtualized either.
Consequences:
* without admin rights no program can save Microsoft user words through `ILexPronounce` (the save at release
  fails silently, the words are gone when the program closes);
* the engine reads a lexicon only if an administrator put it in `...\TTS\Lex`.

So VoiceForge keeps the user's edits in `%LOCALAPPDATA%\VoiceForge\lexicon\staged\microsoft\<user>.lex` and
`install_script('microsoft')` writes a .cmd (run as administrator) that copies the staged one into place.
Before that it copies the file it replaces into `staged\microsoft\admin-backups` (named `000001-<user>.lex`,
`000002-<user>.lex`, ... in install order) and pushes a record of it: `install-<n>.txt` holds that copy's name
(`none` when there was no file) and `installs.txt` the number of recorded installs. `first-install.txt` keeps
the state from before VoiceForge's first install; it is written once and not overwritten while any install is
recorded. Each run of `install_script('microsoft', undo=True)` pops the newest record: it puts that copy back,
or removes the file when there was none before, so running it again after several installs walks back one
install at a time to the state before VoiceForge. `install_script('microsoft', undo='all')` goes back to the
`first-install.txt` state in one step and clears the records. `voiceforge.lexicon.install_state()` reads the
records (nothing is run). A `last-install.txt` left by the older single-record scripts is used once, as install
1. When there is no record at all, undo removes the file only if it is byte-identical to VoiceForge's staged
copy and no older copies are in `admin-backups`; otherwise it changes nothing. Both scripts set every path once (`set "REAL=..."`, `%`
doubled, delayed expansion off) and use it only quoted, never inside a `( ... )` block. That matters because
the engine folder is always under `C:\Program Files (x86)`: the first version of the undo script put an
unquoted path inside `else ( ... )`, the `)` of `(x86)` ended the block, and cmd refused the whole line
(`...<user>.lex) was unexpected at this time.`). `tests/test_lexicon_safety.py` runs both scripts with cmd.exe
against temporary targets whose paths contain `( ) & % ! ^ ' é ; , =` and spaces (administrator check removed
from the copy that runs; the real engine folder is never named).
`voiceforge.lexicon.common.virtualization_active()` returns False for `...\Common Files\microsoft shared` and
`C:\Windows\msagent` without probing (`common.never_virtualized()`: Windows never virtualizes them, measured
in §1 and §6), so nothing is created in the user's VirtualStore for them; other protected folders, such as
`C:\Windows\lhsp\tv`, are still re-checked on every PC.

## 2. L&H TruVoice (tv_enua.dll)

### 2.1 Location [C][V]
* Start-up (`0x10078ce0`, first instance only): `RegOpenKeyA(HKCU, "Software\L&H\TruVoice\TextToSpeech\Dictionary")`,
  `RegQueryValueExA("ENGLISH")` into a 256-byte buffer; if the value exists and the file reads, that file is
  the dictionary. Otherwise `0x1000e9e0` takes the folder of the engine's registered `InprocServer32` and
  `english.dic` there is read (`0x1007f8a0`, `fopen(path, "r")`); a missing file is an empty dictionary.
* Save (`0x1000eb90`), called when the lexicon interface is released with changes (`0x10030670`, dirty flag
  `0x101286cc`): if the path did not come from the registry, a message box asks "Save Lexicon in: <path> ?"
  (No opens a Save As dialog through comdlg32); then `OpenFile(OF_CREATE|OF_WRITE)`, one `_lwrite` per string,
  and `RegCreateKeyA` + `RegSetValueExA("ENGLISH", path)`. A failed open shows "Cannot save lexicon file".
* Verified: with the HKCU value naming a VoiceForge-written file (shown to the engine by
  `sapi4render --reg-override`, the registry itself untouched) the stock engine speaks `zorbly` bit-identically
  to `hello` when the file maps `ZORBLY` to `HeLO1`.
* `C:\Windows\lhsp\tv` **is** virtualized [V]: when an MS Agent program saves words without admin rights the
  file lands in `%LOCALAPPDATA%\VirtualStore\Windows\lhsp\tv\english.dic` and the HKCU value names
  `C:\WINDOWS\lhsp\tv\english.dic`. A file another program puts into the VirtualStore copy is seen as well,
  whoever created the VirtualStore folder [V]: probe files in VirtualStore folders that Python (64-bit, not
  virtualized) had just created were seen by `sapi4render stat` for `C:\Windows\lhsp\tv`,
  `C:\Program Files (x86)\Common Files` and a `Program Files (x86)` folder that does not exist. (An earlier
  version of this section said Windows ignores VirtualStore folders created by another program; the
  re-measurement contradicts that. The folder that was not seen was under `...\microsoft shared`, which is not
  virtualized at all, §1.4.) VoiceForge still only *reads* VirtualStore copies: only virtualized programs of
  that one user see them (64-bit and elevated programs see the real folder), and Windows excludes some engine
  folders. It makes TruVoice use its own file through the per-user HKCU value instead
  (`install_script('truvoice')`, a .cmd with `reg add HKCU\...\Dictionary /v ENGLISH`, no admin rights).
  The script first reads the value with `reg query` and saves what it replaces in `registry-before.txt` next to
  VoiceForge's `english.dic` (`none`, or `sz:`/`ex:` and the old data); a re-run while the value already names
  VoiceForge's file keeps that record. The undo script (`undo=True` or `'all'`) changes the value only while it
  still names VoiceForge's file: it puts the saved setting back, or deletes the value when there was none.
  When the value already names a dictionary of the user's own in an ordinary folder, VoiceForge edits that
  file directly and `install_script('truvoice')` refuses (it would switch TruVoice away from it).

### 2.2 Format [C][V]
No header. For each word: `WORD\0PRON\0` (ANSI). Reader `0x1007f6a0` (`fscanf("%100[^")` per string, then
the NUL): word shorter than 40 characters and `isalpha` only, pronunciation shorter than 40 characters and only
`ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz12345@|~&` (string `0x10093a60`); a bad record is skipped
after a message box. At most 5000 words (`0x1388`), upper-cased (`_strupr`) and `qsort`ed (comparator
`0x1007f130`). The engine's writer emits sorted upper-case words; `truvoice.serialize` is byte-identical [V].

### 2.3 Phoneme letters [V]
Mapped by adding every allowed character through `ILexPronounce::Add(CHARSET_ENGINEPHONETIC)` and reading it
back as IPA, plus IPA -> code through `Add(CHARSET_IPAPHONETIC)`:

| code | IPA | code | IPA | code | IPA | code | IPA |
|---|---|---|---|---|---|---|---|
| a | æ | A | eɪ | b | u | c | ʊɹ |
| e | ɛ | E | i | f | aʊ | g | ɔɹ |
| i | ɪ | I | aɪ | k | ɛɹ | o | ɑ |
| O | oʊ | r | ɑɹ | u | ʊ | U | ju |
| v | ʌ | w | ɔ | y | ɔɪ | 3 | ɚ |
| 4 | ɪɹ | 5 | aɪɹ | @ | ə | \| | ɨ |
| C | tʃ | J | dʒ | s | ʃ | z | ʒ |
| X | θ | x | ð | ~ | ŋ | t | ɾ |
| j | ɫ | l m n | syllabic l m n | q | ʔ | d | ɦ |
| Y | j | R | ɹ | B D F G H K L M N P S T V W Z | b d f ɡ h k l m n p s t v w z | 1 / 2 | primary / secondary stress, written after the vowel |

`&` is the word boundary in `ITTSCentral::Phoneme` output; `h`, `p`, `Q` are accepted but have no IPA.
Example: hello = `HeLO1`, tomato = `T|MA1tO` (engine) or `T@MA1tO`.

### 2.4 `ILexPronounce` [V]
* `Get` searches only the user dictionary (`hello` -> LEXERR_NOTINLEX); charsets engine and IPA work.
* `Add` takes engine letters, IPA (stress marks and symbols it has no code for are dropped silently: `ʧ`, `ʤ`,
  `ɝ`, `ː`) or plain text ("sounds like": `GLIM` is converted letter by letter, `JzE1&e1j&I1&e1M`). A digit in
  the word gives LEXERR_INVALIDTEXTCHAR, spaces are removed, an existing word gives LEXERR_ALREADYINLEX.
* No `ILexPronounce2` (E_NOINTERFACE).

## 3. L&H TTS3000 (lhsapi30.dll, ttsmgr32.dll, ttsdct32.dll)

### 3.1 What the engine does [C][V]
At every engine start (`CMode::InitEngine` `0x1002b4b7` -> `0x10027e31`):
1. writes `%WINDIR%\TEMP\~LHSAPI.DCT` (a text header: `[Header]`, `Dictionary Name=Basic SAPI DCT`, `Language=`,
   `Description=Default Dictionary`, `[Data]`); before that it calls `OpenFile(%WINDIR%, OF_DELETE)` on the
   Windows folder itself (a bug: the formatted name is ignored; it fails harmlessly);
2. writes `%WINDIR%\LHSP\U<n>.TMP` (same header, `Dictionary Name=U<n>`), compiles it with the TTS manager
   (`TtsGenUsrDict`; ttsdct32 `GenerateUDct` asks `tmpnam()` for `\sXXX.` scratch names in the root of the
   current drive and keeps them in 56-byte buffers `0x6209fe20` / `0x6209fe58`) into `U<n>.DCB`, deletes the
   TMP, loads the DCB (`TtsLoadUsrDict`) and **deletes the DCB too** (`OpenFile(OF_DELETE)`);
3. loads the permanent dictionaries named in `HKLM\SOFTWARE\L&H\TTS\SAPI\USERDICT` (`Default`) and
   `HKLM\SOFTWARE\L&H\TTS\V6.0\SAPI\USERDICT` (`<language name>`), read with KEY_READ (`0x1002b96e`,
   `0x1002bab2`). Neither key exists on this PC.

Without overlays these writes go to `C:\Windows\Temp` (writable for users) and, virtualized, to
`%LOCALAPPDATA%\VirtualStore\Windows\LHSP` (the empty folder from earlier test runs on this PC comes from there).

### 3.2 `ILexPronounce` [V]
* `Add` edits the in-memory U<n> dictionary only: words are gone when the engine instance is released.
* `Add` checks nothing: any string is stored, and a wrong one can make the whole sentence silent (a test render
  of `quux` = `k w u: k s` produced no audio). Measured with `hello zorbly world, this is a longer sentence
  with several words` (4.41 s without an entry): `XXXX` and `z'O.bliX` gave 0.00 s, while `z'O.bli`, `z`,
  `'zO`, `b@@@`, `z'O.b#li` and `q` gave 3.99-4.68 s. In these 9 tries the sentence was either complete or
  completely silent, never partly cut. A saved word only matters when it occurs in the text (`hello world`
  is unaffected by a bad `zorbly`). So `lexicon.test()` warns when a render has no audio (shorter than 0.05 s
  or quieter than about -60 dBFS) and the text has letters. When saved words occur in the text it renders
  once more without them (about 1 s more, only in that case) and names the words. For `hello zorbly world` with
  `zorbly` = `XXXX` the real engine gives:
  `the engine produced no audio with your words (1.65 s without them): TTS3000 does not check pronunciation
  codes, and one it cannot use silences the whole sentence: zorbly = XXXX`. `problems('tts3000')` still cannot
  find such codes offline.
* `Get` finds only words added in the same session (others: E_INVALIDARG, not LEXERR_NOTINLEX); IPA is not
  accepted anywhere (E_INVALIDARG). No `ILexPronounce2`.
* Notation: the language's L&H phonetic alphabet, the same strings `ITTSCentral::Phoneme` returns
  (British English: hello `hE.'lo&U`, tomato `t$.'mA.to&U`): `'` before the stressed syllable, `.` between
  syllables, `&` ties diphthongs. A session entry such as `zorbly` = `z'O.bli` changes the render [V].

### 3.3 What VoiceForge does
It keeps a per-user word list (`%LOCALAPPDATA%\VoiceForge\lexicon\tts3000\<language>.json`,
`voiceforge.lexicon.tts3000/1`) and adds the words through `ILexPronounce` before every VoiceForge test render
(`sapi4render lex script ... --out`). MS Agent does not see them. Open: the `[Data]` syntax of the dictionary
source and the `.DCB` format, needed to build permanent dictionaries; the L&H Lexicon editor
(`ITTSDialogs::LexiconDlg`, `<Lng>lxd60.dll` `UDE32_Execute`) makes them interactively.

## 4. sapi4render 1.2: `lex`, `stat` and the sandbox

### 4.1 `lex`
```
sapi4render lex get|add|remove|query|script|render --voice V [engine options]
           [--word W] [--pron P] [--charset ipa|text|engine] [--pos N] [--sense N] [--lexicon N]
           [--script OPS.tsv] [--text T | --text-file F --out X.wav [--dump-segments S.json]]
```
`QueryInterface` on the selected engine's `ITTSCentral` for `ILexPronounceW` / `ILexPronounce2W` (declared in
`sapi4.h`), the operations in order, then (with `--out`) a render on the **same** engine instance, then the
release (TruVoice and Microsoft save their dictionary here). The script is UTF-8 TSV,
`op<TAB>word<TAB>pron<TAB>pos<TAB>charset<TAB>lexicon` (empty = default, `#` = comment). Output: one JSON object
with `interfaces`, `results` (`hr`, `hr_name` with the LEXERR names, `ok`, `pron`, `codepoints`, `pos`),
`render`, `blocked_registry_writes`, `blocked_file_writes`, `messageboxes` and `file_log` (overlay hits,
blocked writes, answered message boxes). Defaults for `lex`: `--charset ipa`, `--msgbox yes`.

### 4.2 Engine sandbox options (all commands)
* `--overlay FROM=TO`: engine file calls on a path under FROM use TO instead (prefix on a folder boundary,
  case-insensitive). Writes always go to TO (its parent folders are created, never TO itself); reads use TO when
  it exists, else the original. Hooked in every engine DLL's import table: `CreateFileA/W`, `OpenFile`,
  `_lopen`, `_lcreat`, `CreateDirectoryA/W`, `RemoveDirectoryA`, `DeleteFileA/W`, `MoveFile(Ex)A`, `CopyFileA`,
  `Get/SetFileAttributes`, `FindFirstFileA`, and msvcrt's `fopen`, `_wfopen`, `_open`, `_mkdir`, `_rmdir`,
  `remove`, `_unlink`, `rename`, `_access` (a redirected msvcrt call goes to msvcrt.dll's own wide function so
  the `FILE*` belongs to the engine's CRT).
* `--sandbox`: every other engine write (create, truncate, delete, rename, mkdir) is refused with
  ERROR_ACCESS_DENIED / EACCES and logged (`[fileguard]`).
* `--temp-dir DIR`: msvcrt `tmpnam()` names point into DIR (TTS3000's dictionary compiler).
* `--msgbox yes|no|off`: `MessageBoxA/W/ExA/ExW` in engine DLLs are answered without showing anything.
* `--reg-override "KEY|VALUE=DATA"` (since 1.0) now also works when KEY does not exist: opening it returns a
  private fake handle whose values are the overlay's, so TruVoice can be shown a `Dictionary\ENGLISH` value.
  The registry write guard is unchanged: nothing is ever written.

### 4.3 `stat`
`sapi4render stat PATH...` prints, for each path, whether this 32-bit, manifest-less (therefore UAC-virtualized)
process sees it, plus the process's virtualization flag. `voiceforge.lexicon.common.virtualization_active(folder)`
puts a probe file in the VirtualStore copy of the folder, asks `stat` whether it shows up at the real path,
and removes the probe and any folder it created. It skips the probe (False) for the folders Windows never
virtualizes: `...\Common Files\microsoft shared` and everything below it, and `C:\Windows\msagent`.

## 5. What a user needs to know
* **Microsoft voices:** your words are per Windows user, but on Windows 10/11 MS Agent cannot save them by itself
  and only reads them from `...\SpeechEngines\TTS\Lex`. Edit them in VoiceForge, then run the generated install
  script once as administrator after each batch of edits. Close every program using a Microsoft voice for the
  change to take effect. Uninstalling a Microsoft voice deletes the Lex folder: export your words first.
* **TruVoice:** run the generated setup script once (no admin rights): TruVoice then reads VoiceForge's
  `english.dic` for your Windows user, and later edits need no script. Words: letters only, at most 5000.
* **TTS3000:** your words work in VoiceForge's renders only; MS Agent keeps using the stock pronunciations.
  Test each word: a code the engine cannot use silences the whole sentence, and the test says so.
* **Backups.** VoiceForge backs a dictionary up before every change (`%LOCALAPPDATA%\VoiceForge\lexicon\backups\
  <engine>`). It keeps the newest 30 of these, plus, in `original\`, the dictionary as it was before
  VoiceForge first changed it. That copy is never deleted (`lexicon.original_backup()`; `backups()` lists it
  last). When there was no dictionary then, a marker file says so. For a dictionary VoiceForge had already
  changed before this rule existed, the oldest backup still there is kept in its place. The pinned copy is
  made even with `backup=False`.
* **Import with replace** (`import_csv(..., replace=True)`, CLI `import --replace`): the file's words become the
  whole dictionary. VoiceForge refuses it when the file has no usable row, so an import never empties the
  dictionary. When some rows are skipped (bad word, bad pronunciation, a header it does not know) it raises
  `ConfirmationRequired`, whose `.report` lists the skipped rows and the words that would be removed. Nothing
  changes until the call is repeated with `confirm=True` (CLI `--yes`). `dry_run=True` only reports. Headers
  such as `Name;Pronunciation` from a spreadsheet are recognised.
* **Restore** checks the whole backup before writing. It refuses a file of another format, a file over 16 MB,
  and one with an entry the engine would reject. Such an entry would make the Microsoft engine ignore every
  word, or make TruVoice show message boxes inside MS Agent, or (TTS3000) has an unknown part of speech.
  Nothing is changed then. `restore(..., repair=True)` (CLI `restore --repair`) restores only the readable
  entries. `check_backup()` lists the problems without restoring.
* VoiceForge never writes the registry, Program Files or Windows; tests and previews run the engines in the
  sandbox above.

## 6. How it was verified
* Microsoft: `sapi4render lex` in the sandbox on the installed engine: Add/Get/Remove/GetFrom/QueryLexicons
  results above; the engine-written file parsed by `ms.parse`; VoiceForge-written files loaded by the engine
  (segment dump of "a tomato for Zorbly" = `AH0 T AH0 M AA1 T OW0 F AO1 R Z AO1 R B L IY0`); 16 file variants
  and all 15 vowels with stress 2 tried. Tests: `tests/test_lexicon_engine.py`.
* TruVoice: engine-written dictionary byte-identical to `truvoice.serialize`; HKCU-named dictionary changes the
  output (bit-identical to the target word); symbol table from 62 Add/Get round trips.
* TTS3000: file activity traced with `--apitrace`; session words change the render.
* UAC: process token flags of AgentSvr.exe, delttsul.exe, ace.exe, lhtext.exe and sapi4render.exe; small 32-bit
  probes for reads and writes in the engine folders. All probe files were removed and the user's VirtualStore
  folder was left as it was found. Re-measured with `common.virtualization_active()` on 2026-12-01 (VirtualStore
  folders created by the probe): `C:\Windows\lhsp\tv` True, `C:\Windows\msagent` False, `...\Common Files` True,
  `...\Common Files\microsoft shared` False, `...\microsoft shared\SpeechEngines\TTS` False, a missing
  `Program Files (x86)` folder True; the VirtualStore tree was identical before and after.
* Safety fixes (`tests/test_lexicon_safety.py`, no engine needed): the Microsoft install and undo scripts are run
  by cmd.exe against temporary targets, including paths with `(x86)`. Those tests fail when the first version
  of the undo script is patched back in. Each test runs install and undo several times in a row
  (two installs undone twice give the original file back; undo all after three installs; an older
  `last-install.txt`). The TruVoice scripts run with `reg` replaced by a Python stand-in that keeps a fake value
  (and answers `reg query` like reg.exe), so saving and restoring a previous setting is tested too. Also covered: the import, restore and backup rules of §5, and the test-render
  warnings (with a mocked engine). Against the real engines (`tests/test_lexicon_engine.py`): the TTS3000
  silence warning, and the Microsoft "pronunciation not used" warning with no false alarms.
