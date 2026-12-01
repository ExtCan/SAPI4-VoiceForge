# Build and provenance scripts

These scripts produced data that ships in the package, or the evidence cited in the docs. They are
kept for provenance and for rebuilding. They are not part of the `voiceforge` package. Run them from
the `VoiceForge` folder with the package on the path, for example:

```powershell
$env:PYTHONPATH = "."; py -X utf8 research\build_scripts\frontend_data\harvest.py
```

The intermediate engine captures, a `corpus/` folder next to the scripts, were deleted to save
space. The capture steps below recreate them. They need Windows and the original engine through
`tools/sapi4render`.

## `frontend_data/`: the offline front end and prosody data in `voiceforge/ms/data/`

Rebuild order:

1. `harvest.py`: collects the vocabulary and a sentence corpus from text already on the machine:
   Python standard library docstrings, the pack's text files, the docs and notes, and the strings
   in msttssyn.dll. It writes `corpus/vocab.tsv` and `corpus/sentences.txt`.
2. `capture_lex.py`, `capture_tokens.py`, `capture_carrier.py`: capture the engine's pronunciation of
   every word and token (numbers, ordinals, years, letters, abbreviations) with
   `sapi4render --dump-segments`.
3. `capture_pros.py`: renders the sentence corpus with the engine and keeps the front-end records
   and segments (`corpus/pros_<voice>.json`). `corpus_parse.py` turns those into training data.
4. `lts_train.py` / `lts2.py`: train the letter-to-sound tree on the engine-derived lexicon.
5. `build_data.py`: writes `lexicon.tsv.gz`, `lts.json.gz` and `frontend_tables.json.gz`.
6. `capture_months.py`: adds the engine's date-context month readings (the `month` table) to
   `frontend_tables.json.gz`. **Run it after `build_data.py`**, which rewrites that file without it.
7. `fit_prosody.py`: fits `prosody_model.json.gz` on the first 1000 sentences and reports on the
   last 200.
8. Evaluation: `eval_lts.py`, `eval_pros.py`, `eval_full.py`, `cmp_engine.py`, `cmp_research.py`,
   `check_builder.py`, `segbuild.py`, `unitcheck.py`. `demo.py` renders comparison WAVs.

Note: `lts_train.py` also used word stems from a hunspell `en_US.dic` found on the build machine,
as extra query words for the engine. Only the trained tree is shipped, not the word list.

## `encoder_bench/`

* `bench.py`: the encoder resynthesis benchmark (decode → encode → decode, segmental SNR) quoted
  in `docs/VOICE_DESIGN.md`.
* `make_demo.py`: parameter sweeps, presets, adaptation and unit-replacement demo with measurements.

## `sapi4render_checks/`

* `verify_dump.py`: shows that `--dump-segments` plus the bit-exact back end reproduce the engine's
  PCM (15/15, cited in `docs/formats/sapi4.md`).
* `verify_variants.py`: the same for CFG variants (whisper/FIR, reverb, monotone) and `--isolated`.
* `dbg_robo2.py`: the RoboSoft reverb check cited in `docs/formats/sapi4.md`.
* `stress.py`: stability check of sapi4render (mode list, exit codes, teardown).

## `truvoice_measurements/` (second build round)

These are the measurement scripts behind the TruVoice parameter limits in `voiceforge/tv/backend.py`,
`docs/formats/truvoice.md` and `Decompiled/notes/truvoice.md`:

* clipping scans (`t_scan.py`, `t_jitgrid.py`, `t_clip.py`);
* the effect trims (`t_trim2.py`);
* the frication and formant limits (`t_fmax.py`, `t_fsplain.py`, `t_combo2.py`);
* the hoarse-effect tuning (`t_hoarse*.py`).

## `lh_character/` (second build round)

* `verify_presets.py`: builds and renders all 72 TTS3000 character presets (8 presets × 9
  languages). `tests/test_lh_presets.py` cites it.
* `fid/fidelity.py`: the text-route fidelity check (tools/lhtext against the installed engine,
  44/44 identical).
* `f0steps.py`, `f0stat.py`, `settings_check.py`, `jpjcore.py`: measurements of the pitch and speed
  steps per language, including Japanese's 3-semitone steps.
* `spy/apispy.c` (build with `spy/b.cmd`): the API-trace debugger that recorded how LHSAPI30 drives
  ttsmgr32, ENGCT160 and the voice DLL (`docs/formats/lh-truvoice.md`).

## `../truvoice_re/`

The TruVoice reverse-engineering tools: `tvre.py`, a cached cross-reference index over
`research/dis.py`, and `exp.py`, `sweep*.py` and `safety*.py` (patch and render experiments). Notes:
`Decompiled/notes/truvoice.md`.

These were written as scratch scripts during the build and may contain absolute paths from the build
machine.
