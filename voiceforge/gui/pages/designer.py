"""Designer: a new Microsoft voice from a base voice, a preset and sliders, with an A/B preview.

Every :class:`voiceforge.ms.transform.VoiceDesign` parameter has a control. Preview applies the
design to a copy of the base voice (never the base itself), renders the sentence with the new voice
(B) and with the base voice (A) through the best available path, and keeps the result as a
candidate. "Keep as new voice" adds the candidate to the open voices (unsaved); "Save as .vce"
writes it.
"""
from __future__ import annotations

import json
import tkinter as tk
from types import SimpleNamespace
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

from ... import cli, limits
from ...errors import VoiceForgeError
from ..widgets import (ClipPlayer, FlowRow, LimitBadge, ParamSlider, ScrollFrame, TextPanel, VoiceChooser,
                       badge_for_tier, button, check, combo, entry, fmt_num, limit_bounds, spin, wrap_label)
from .base import Page

__all__ = ['DesignerPage', 'variant_line', 'parse_variant_line', 'SLIDER_EXAMPLES', 'report_lines',
           'report_detail_lines']

SLIDER_EXAMPLES = {
    'pitch_scale': '1.3 = clearly higher, 1.7 = child-like, 0.6 = giant. Beyond about x1.33 or x0.75 the stored '
                   'pitch periods are rescaled automatically.',
    'speed_scale': '1.2 = 20 % slower, 0.85 = brisk. It is a duration factor: bigger = slower.',
    'formant_shift': '1.2 = smaller, younger head; 0.8 = bigger, deeper. Takes about half a minute to apply.',
    'bandwidth_scale': '0.6 = sharp, ringing, robotic; 1.5 = soft and muffled.',
    'tilt_db_per_oct': '+2 = brighter and thinner; -2 = darker and warmer.',
    'breathiness': '0.3 = a little breathy, 0.8 = whispery. Takes about half a minute to apply.',
    'roughness': '0.3 = slightly rough, 0.7 = creaky and old.',
    'loudness_db': '+3 = a little louder, -6 = half as loud. Loud voices can clip.',
}

DURATION_CLASSES = [
    ('vowel', 'Vowels (AA, IY, OW ...)'), ('consonant', 'All consonants'), ('stop', 'Stops (P, T, K, B, D, G)'),
    ('fricative', 'Fricatives (S, F, SH, TH ...)'), ('affricate', 'Affricates (CH, JH)'),
    ('nasal', 'Nasals (M, N, NG)'), ('liquid', 'Liquids (L, R)'), ('glide', 'Glides (W, Y)'),
]

ENGINE_CHOICES = [('auto', 'Best available'), ('engine', 'Original engine (exact)'),
                  ('hybrid', 'Hybrid (engine front end)'), ('python', 'Offline python')]


#: what each part of the design report means, in words (the keys are those of transform.apply_design)
REPORT_LABELS = {
    'periods': 'Stored pitch periods rescaled to match the new pitch',
    'formant_warp': 'Vocal tract (formants) changed',
    'bandwidth': 'Formant bandwidth changed',
    'lsf_level': 'Loudness evened out after the filter change (level compensation)',
    'excitation_eq': 'Voice source EQ / brightness changed',
    'breathiness': 'Breath noise added',
    'roughness': 'Roughness added',
    'cfg_header': 'Header of the variants file (.cfg) updated',
}


def report_lines(rep: Optional[dict]) -> List[str]:
    """The design report of ``transform.apply_design`` as short sentences, one per change."""
    out: List[str] = []
    for k, val in (rep or {}).items():
        if k in ('name', 'guid', 'warnings'):
            continue
        if k == 'pitch' and isinstance(val, dict):
            old, new = val.get('old_hz'), val.get('new_hz')
            if old is not None and new is not None and old != new:
                out.append('Pitch: %s Hz -> %s Hz' % (cli._fmt(old), cli._fmt(new)))
        elif k == 'durations' and isinstance(val, dict) and val.get('mean_scale') is not None:
            f = float(val['mean_scale'])
            if abs(f - 1.0) > 0.005:
                out.append('Timing: sounds %.0f %% %s on average' % (abs(f - 1.0) * 100,
                                                                     'longer (slower)' if f > 1 else 'shorter (faster)'))
            if val.get('clamped'):
                out.append('Some durations were capped at the engine limit')
        elif k == 'loudness' and isinstance(val, dict) and val.get('db'):
            out.append('Loudness: %+.1f dB' % float(val['db']))
        elif k in REPORT_LABELS:
            out.append(REPORT_LABELS[k])
    return out


def report_detail_lines(rep: Optional[dict]) -> List[str]:
    """The raw measurements of the design report (for the "technical details" view)."""
    out: List[str] = []
    for k, val in (rep or {}).items():
        if k == 'warnings' or isinstance(val, (list, dict)) and len(str(val)) > 160:
            continue
        out.append('%s: %s' % (k, cli._fmt(val) if not isinstance(val, dict) else
                               ', '.join('%s=%s' % (a, cli._fmt(b)) for a, b in list(val.items())[:6])))
    return out


def variant_line(v: dict) -> str:
    """One editable line for a variant dict: ``NAME = effect, effect ; tag=TAG ; pitch=1.2 ; hidden``."""
    effs = ', '.join(e if isinstance(e, str) else json.dumps(e) for e in v.get('effects') or [])
    parts = ['%s = %s' % (v.get('name') or '{name} Variant', effs)]
    if v.get('chr_tag'):
        parts.append('tag=%s' % v['chr_tag'])
    if v.get('pitch_scale') not in (None, 1, 1.0):
        parts.append('pitch=%g' % v['pitch_scale'])
    if v.get('hidden'):
        parts.append('hidden')
    return ' ; '.join(parts)


def parse_variant_line(line: str) -> dict:
    """Inverse of :func:`variant_line` (raises CLIError with a readable message)."""
    head, *opts = [p.strip() for p in line.split(';')]
    name, sep, effs = head.partition('=')
    if not sep:
        raise cli.CLIError('variant line %r needs "NAME = effect, effect" (e.g. "{name} on the Phone = telephone")'
                           % line)
    effects = [e.strip() for e in effs.split(',') if e.strip()]
    d: Dict[str, Any] = {'name': name.strip() or '{name} Variant', 'effects': effects}
    for o in opts:
        k, s, v = o.partition('=')
        k = k.strip().lower()
        if k == 'hidden' and not s:
            d['hidden'] = True
        elif k == 'tag' and s:
            d['chr_tag'] = v.strip()
        elif k == 'pitch' and s:
            try:
                d['pitch_scale'] = float(v)
            except ValueError:
                raise cli.CLIError('bad pitch=%r in variant line %r' % (v, line)) from None
        elif k:
            raise cli.CLIError('unknown variant option %r in %r (use tag=, pitch=, hidden)' % (o, line))
    if not effects and 'pitch_scale' not in d:
        raise cli.CLIError('variant %r has no effects' % d['name'])
    return d


class DesignerPage(Page):
    key = 'designer'
    title = 'Designer'
    subtitle = 'Shape a new voice from Sam, Mary, Mike or one of yours, then compare it with the original.'
    help_topic = 'designing'
    nav_tip = 'Design a new Microsoft voice: presets, a slider for every parameter and an A/B preview.'

    def build(self, body: ttk.Frame) -> None:
        from ...ms import presets, transform
        from ...studio.server import design_schema
        self.schema = design_schema()
        self.R = transform.RANGES
        self.candidate: Optional[Tuple[Any, str]] = None     # (voice, design key)
        self._base_cache: Dict[str, Any] = {}
        self.preset_mode: Optional[str] = None
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(1, weight=1)
        # ---- top: base, preset, name
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        top.columnconfigure(0, weight=1)
        row1 = FlowRow(top, gap=18)
        row1.grid(row=0, column=0, sticky='ew')
        self.base = row1.add(VoiceChooser(row1, self.app, 'Base voice:', 'The voice the design starts from. It is never '
                                          'changed: the design is applied to a copy with a fresh GUID.',
                                          follow_current=False, on_change=lambda ref: self._invalidate(), width=26))
        nm = row1.add(ttk.Frame(row1))
        ttk.Label(nm, text='New name:').pack(side='left', padx=(0, 6))
        self.name = tk.StringVar()
        entry(nm, self.name, 'Name of the new voice as SAPI 4 and MS Agent list it (ANSI characters, up to 261). Empty '
                             '= "<base> Design" or the preset name.', width=26).pack(side='left')
        row2 = FlowRow(top)
        row2.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        row2.add(ttk.Label(row2, text='Preset:'))
        self.preset = tk.StringVar(value='(none)')
        self.preset_names = ['(none)'] + presets.names()
        self.preset_box = row2.add(combo(row2, self.preset, self.preset_names, 'A ready-made starting point. Choose '
                                         'one and press Load: every control below is set from it.', width=16))
        self.preset_box.bind('<<ComboboxSelected>>', lambda e: self._preset_info())
        row2.add(button(row2, 'Load preset', self.load_preset, 'Set every control from the chosen preset (your current '
                        'settings are replaced).'))
        self.use_preset_base = tk.BooleanVar(value=True)
        row2.add(check(row2, "use the preset's base voice", self.use_preset_base, 'When loading a preset, also switch '
                       'the base voice to the one the preset was tuned on (for example Mary for "child").'), gap=12)
        self.preset_desc = wrap_label(ttk.Label(top, text='', style='Sub.TLabel', justify='left'))
        self.preset_desc.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        # ---- left: parameters
        sf = ScrollFrame(body)
        sf.grid(row=1, column=0, sticky='nsew', padx=(0, 16))
        inner = sf.inner
        inner.columnconfigure(0, weight=1)
        self.sliders: Dict[str, ParamSlider] = {}
        self.limit_spins: List[Tuple[ttk.Spinbox, str]] = []     # spin boxes whose range follows extreme mode
        self.badges: List[LimitBadge] = []
        row = 0

        def section(text: str) -> None:
            nonlocal row
            ttk.Label(inner, text=text, style='Section.TLabel').grid(row=row, column=0, sticky='w', pady=(10, 4))
            row += 1
        spec = {s['key']: s for s in self.schema['sliders']}
        groups = [('Pitch and tempo', ['pitch_scale', 'speed_scale']),
                  ('Vocal tract and timbre', ['formant_shift', 'bandwidth_scale', 'tilt_db_per_oct', 'breathiness',
                                              'roughness', 'loudness_db'])]
        for title, keys in groups:
            section(title)
            for k in keys:
                s = spec[k]
                lim = 'ms.%s' % k
                ps = ParamSlider(inner, s['label'], s['min'], s['max'], s['default'], s['step'], s['unit'], s['help'],
                                 rec=(s['rec_min'], s['rec_max']), example=SLIDER_EXAMPLES.get(k, ''),
                                 on_change=lambda v: self._invalidate(), limit=lim if limits.has(lim) else None,
                                 tier=(lambda v: limits.tier('ms.pitch_scale', v, self._ms_ctx()))
                                 if k == 'pitch_scale' else None)
                ps.grid(row=row, column=0, sticky='ew', pady=2)
                self.sliders[k] = ps
                row += 1
            if title.startswith('Pitch'):
                row = self._pitch_extras(inner, row)
            else:
                row = self._timbre_extras(inner, row)
        section('Durations by sound class')
        dur = ttk.Frame(inner)
        dur.grid(row=row, column=0, sticky='ew')
        row += 1
        self.durations: Dict[str, tk.StringVar] = {}
        for i, (cls, label) in enumerate(DURATION_CLASSES):
            var = tk.StringVar(value='1.00')
            self.durations[cls] = var
            ttk.Label(dur, text=cls.title()).grid(row=i // 3, column=(i % 3) * 3, sticky='w', pady=2, padx=(0, 4))
            lo, hi = limit_bounds('ms.duration_scale')
            sp = spin(dur, var, lo, hi, 0.05, lambda lab=label: 'Duration factor of %s, on top of the overall Duration '
                      'slider. 1 = unchanged, 1.3 = 30 %% longer, 0.8 = shorter. Range %s.'
                      % (lab.lower(), self._range_text('ms.duration_scale')), width=5, command=self._invalidate)
            sp.grid(row=i // 3, column=(i % 3) * 3 + 1, sticky='w')
            self.limit_spins.append((sp, 'ms.duration_scale'))
            b = LimitBadge(dur, var, 'ms.duration_scale')
            b.grid(row=i // 3, column=(i % 3) * 3 + 2, sticky='w', padx=(2, 10))
            self.badges.append(b)
        section('Identity (empty = keep the base voice\'s)')
        idf = ttk.Frame(inner)
        idf.grid(row=row, column=0, sticky='ew')
        row += 1
        self.gender = tk.StringVar(value='keep')
        ttk.Label(idf, text='Gender').grid(row=0, column=0, sticky='w')
        combo(idf, self.gender, ['keep', 'male', 'female', 'neutral'], 'Gender the voice reports to SAPI 4 programs '
              '(MS Agent can pick voices by gender). It does not change the sound.', width=9).grid(
            row=0, column=1, sticky='w', padx=(6, 18))
        self.age = tk.StringVar(value='keep')
        ttk.Label(idf, text='Age').grid(row=0, column=2, sticky='w')
        combo(idf, self.age, ['keep'] + ['%s (%d)' % (k, v) for k, v in presets.TTSAGE.items()],
              'Age the voice reports (SAPI 4 TTSAGE). It does not change the sound.', width=14).grid(
            row=0, column=3, sticky='w', padx=6)
        self.speaker = tk.StringVar()
        self.style_var = tk.StringVar()
        ttk.Label(idf, text='Speaker').grid(row=1, column=0, sticky='w', pady=(6, 0))
        entry(idf, self.speaker, 'Speaker description shown by SAPI 4 programs (for example "Captain Pip").', width=14
              ).grid(row=1, column=1, sticky='ew', padx=(6, 18), pady=(6, 0))
        ttk.Label(idf, text='Style').grid(row=1, column=2, sticky='w', pady=(6, 0))
        entry(idf, self.style_var, 'Style description shown by SAPI 4 programs (for example "Cartoon").', width=14
              ).grid(row=1, column=3, sticky='ew', padx=6, pady=(6, 0))
        idf.columnconfigure(1, weight=1)
        idf.columnconfigure(3, weight=1)
        section('Effect variants (extra modes with their own GUID)')
        wrap_label(ttk.Label(inner, text='One per line:  NAME = effect, effect ; tag=TAG ; pitch=1.2 ; hidden    ({name} '
                                         '= the voice name)', style='Small.TLabel')).grid(row=row, column=0, sticky='ew')
        row += 1
        self.variants_text = TextPanel(inner, self.app, height=4, readonly=False, mono=True, wrap='none', width=30,
                                       tooltip='Effect variants to add, one per line, for example\n'
                                               '{name} on the Phone = telephone, gain:3\n'
                                               '{name} Whispering = whisper, gain:12 ; tag=Whisper\n'
                                               'Effects: whisper, monotone, robot, robot2, hall, room, stadium, '
                                               'space, comb, telephone, radio, megaphone, tinny, muffled, pipe, '
                                               'reverb:1..7, bandpass:LO:HI, lowpass:HZ, highpass:HZ, '
                                               'resonator:HZ:BW, gain:DB. The Variants & Effects page edits them '
                                               'later too.')
        self.variants_text.grid(row=row, column=0, sticky='ew', pady=(2, 4))
        self.variants_text.text.bind('<<Modified>>', self._variants_modified)
        row += 1
        opts = FlowRow(inner, gap=18)
        opts.grid(row=row, column=0, sticky='ew')
        row += 1
        self.keep_variants = tk.BooleanVar(value=True)
        opts.add(check(opts, "keep the base voice's variants", self.keep_variants, 'Copy the base voice\'s own effect '
                       'variants (for Mary: Mary in Hall, Female Whisper...) into the new voice, renamed and with fresh '
                       'GUIDs.', command=self._invalidate))
        self.level_comp = tk.BooleanVar(value=True)
        opts.add(check(opts, 'level compensation', self.level_comp, 'Keep each frame\'s loudness when formants or the '
                       'EQ change (recommended). Turn off to hear the raw filter change.', command=self._invalidate))
        sd = opts.add(ttk.Frame(opts))
        ttk.Label(sd, text='Seed').pack(side='left')
        self.seed = tk.StringVar(value='1')
        spin(sd, self.seed, 0, 99999, 1, 'Random seed of the breathiness and roughness edits: the same seed gives '
             'the same voice again.', width=7, command=self._invalidate).pack(side='left', padx=6)
        # ---- right: preview
        right = ttk.Frame(body)
        right.grid(row=1, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(6, weight=1)
        ttk.Label(right, text='Preview', style='Section.TLabel').grid(row=0, column=0, sticky='w')
        self.text = tk.StringVar(value=self.app.settings.preview_text or cli.DEFAULT_TEXT)
        entry(right, self.text, 'The sentence both voices speak. SAPI 4 tags such as \\Pit=150\\ or \\Spd=120\\ work '
                                'on the engine path.', width=20).grid(row=1, column=0, sticky='ew', pady=(4, 6))
        eng = ttk.Frame(right)
        eng.grid(row=2, column=0, sticky='ew')
        eng.columnconfigure(1, weight=1)
        ttk.Label(eng, text='Speak with:').grid(row=0, column=0, sticky='w')
        self.engine = tk.StringVar(value=ENGINE_CHOICES[0][1])
        combo(eng, self.engine, [c[1] for c in ENGINE_CHOICES], 'Which synthesis path renders the preview. Best '
              'available = the original engine when the tools are present (exact), otherwise the offline python path '
              '(close, not identical).', width=18).grid(row=0, column=1, sticky='ew', padx=6)
        ttk.Label(eng, text='as').grid(row=1, column=0, sticky='e', pady=(4, 0))
        self.variant = tk.StringVar(value='(the voice itself)')
        self.variant_box = combo(eng, self.variant, ['(the voice itself)'], 'Speak as the voice itself or as one of its '
                                 'effect variants (filled after the first preview).', width=18)
        self.variant_box.grid(row=1, column=1, sticky='ew', padx=6, pady=(4, 0))
        acts = FlowRow(right)
        acts.grid(row=3, column=0, sticky='ew', pady=(8, 4))
        self.preview_btn = acts.add(button(acts, 'Preview A/B', self.preview, 'Apply the design to a copy of the base '
                                           'voice and speak the sentence with both: A = base, B = new. Formant and '
                                           'breathiness edits take about half a minute.', style='Accent.TButton'))
        self.keep_btn = acts.add(button(acts, 'Keep as new voice', self.keep, 'Add the designed voice to the open '
                                        'voices (unsaved) so Units, Variants, Identity and Build can work on it.'))
        self.save_btn = acts.add(button(acts, 'Save as .vce…', self.save_vce, 'Write the designed voice (.vce, plus '
                                        '.cfg when it has variants). Nothing is installed.'))
        self.player_a = ClipPlayer(right, self.app, 'A  base voice', 'the base voice')
        self.player_a.grid(row=4, column=0, sticky='ew', pady=(8, 2))
        self.player_b = ClipPlayer(right, self.app, 'B  new voice', 'the designed voice', style='Accent.TButton')
        self.player_b.grid(row=5, column=0, sticky='ew', pady=(2, 8))
        self.report = TextPanel(right, self.app, height=10, width=30, tooltip='What the design changed, warnings, and '
                                'which synthesis path rendered the preview.')
        self.report.grid(row=6, column=0, sticky='nsew')
        files = FlowRow(right)
        files.grid(row=7, column=0, sticky='ew', pady=(8, 0))
        files.add(button(files, 'Save design…', self.save_design, 'Save these settings as a design file (.json) that '
                         'you can load again here or use with "voiceforge design --design FILE".'))
        files.add(button(files, 'Load design…', self.load_design, 'Load settings from a design file (.json), for '
                         'example one saved here or written by "voiceforge presets NAME --json".'))
        files.add(button(files, 'Reset all', self.reset_all, 'Set every control back to "no change".'))
        self.tech = tk.BooleanVar(value=False)
        files.add(check(files, 'technical details', self.tech, 'Also list the raw measurements of the last design '
                        '(filter gains, period scales...) in the box above.', command=self._redo_report), gap=12)
        self._last_report: Optional[tuple] = None
        self._preset_info()
        self.report.set('How to use the Designer\n', 'h')
        self.report.append('1. Choose a base voice and, if you like, a preset, then press Load preset.\n'
                           '2. Move the sliders. Hover over any control to see what it does and its range.\n'
                           '3. Press Preview A/B: A is the base voice, B your new voice.\n'
                           '4. Happy? Keep it as a new voice or save it as a .vce file.\n', 'muted')

    # ------------------------------------------------------------------ extra controls
    def _pitch_extras(self, inner: ttk.Frame, row: int) -> int:
        f = ttk.Frame(inner)
        f.grid(row=row, column=0, sticky='ew', pady=(4, 0))
        self.set_base_pitch = tk.BooleanVar(value=False)
        self.base_pitch = tk.StringVar(value='120')
        check(f, 'Base pitch', self.set_base_pitch, 'Set an absolute base pitch (Hz) before the Pitch factor. Off = '
              'keep the base voice\'s (Sam 100 Hz, Mary 169 Hz, Mike 113 Hz).', command=self._invalidate).grid(
            row=0, column=0, sticky='w')
        lo, hi = limit_bounds('ms.base_pitch_hz')
        sp = spin(f, self.base_pitch, lo, hi, 1, lambda: 'Base pitch in Hz (%s). Typical: men 90-130, women 160-220, '
                  'children 250-350.' % self._range_text('ms.base_pitch_hz'), width=5, command=self._invalidate)
        sp.grid(row=0, column=1, padx=(4, 4))
        self.limit_spins.append((sp, 'ms.base_pitch_hz'))
        ttk.Label(f, text='Hz', style='Small.TLabel').grid(row=0, column=2, sticky='w')
        b = LimitBadge(f, self.base_pitch, 'ms.base_pitch_hz', enabled=lambda: bool(self.set_base_pitch.get()))
        b.grid(row=0, column=2, sticky='e', padx=(24, 12))
        self.badges.append(b)
        self.set_period = tk.BooleanVar(value=False)
        self.period = tk.StringVar(value='1.00')
        check(f, 'Stored periods', self.set_period, 'Rescale the stored pitch periods by hand. Off = automatic (only '
              'when the pitch factor leaves about 0.75-1.33, where the engine would otherwise sound buzzy).',
              command=self._invalidate).grid(row=0, column=3, sticky='w')
        lo, hi = limit_bounds('ms.period_scale')
        sp = spin(f, self.period, lo, hi, 0.01, lambda: 'Stored-period factor (%s). Usually the same as the pitch '
                  'factor.' % self._range_text('ms.period_scale'), width=5, command=self._invalidate)
        sp.grid(row=0, column=4, padx=4)
        self.limit_spins.append((sp, 'ms.period_scale'))
        b = LimitBadge(f, self.period, 'ms.period_scale', enabled=lambda: bool(self.set_period.get()))
        b.grid(row=0, column=5, sticky='w')
        self.badges.append(b)
        return row + 1

    def _timbre_extras(self, inner: ttk.Frame, row: int) -> int:
        f = ttk.Frame(inner)
        f.grid(row=row, column=0, sticky='ew', pady=(4, 0))
        f.columnconfigure(1, weight=1)
        ttk.Label(f, text='Formant method').grid(row=0, column=0, sticky='w')
        self.method = tk.StringVar(value='envelope')
        combo(f, self.method, ['envelope', 'lsf'], 'How the vocal-tract change is made. envelope (default) refits '
              'every frame and retrains the codebooks: robust for any shift. lsf warps the line spectral frequencies '
              'directly: exact and fast, but only for small shifts.', width=12).grid(row=0, column=1, sticky='w',
                                                                                    padx=6)
        ttk.Label(f, text='Formant warp').grid(row=1, column=0, sticky='w', pady=(6, 0))
        self.warp = tk.StringVar()
        entry(f, self.warp, 'Advanced: a piecewise-linear frequency map applied after the shift, as Hz:Hz pairs, for '
                            'example 500:800, 1500:1300, 2500:3100 (the alien preset). Empty = none.', width=20).grid(
            row=1, column=1, sticky='ew', padx=6, pady=(6, 0))
        ttk.Label(f, text='Excitation EQ').grid(row=2, column=0, sticky='w', pady=(6, 0))
        self.eq = tk.StringVar()
        entry(f, self.eq, 'Advanced: gain points of the voice source as Hz:dB, for example 250:-6, 2500:6 (thinner, '
                          'more presence). Interpolated on a log-frequency axis. Empty = none.', width=20).grid(
            row=2, column=1, sticky='ew', padx=6, pady=(6, 0))
        return row + 1

    def _variants_modified(self, _e=None) -> None:
        t = self.variants_text.text
        if t.edit_modified():
            t.edit_modified(False)
            self._invalidate()

    # ------------------------------------------------------------------ design <-> widgets
    def design_dict(self) -> dict:
        """The design the controls describe (only changed fields); raises CLIError on bad input."""
        d: Dict[str, Any] = {}
        for k, s in self.sliders.items():
            if not s.is_default():
                d[k] = round(s.value, 4)
        if self.set_base_pitch.get():
            d['base_pitch_hz'] = self._num(self.base_pitch.get(), 'base pitch')
        if self.set_period.get():
            d['period_scale'] = self._num(self.period.get(), 'stored-period factor')
        by = {}
        for cls, var in self.durations.items():
            v = self._num(var.get(), '%s duration' % cls)
            if abs(v - 1.0) > 1e-6:
                by[cls] = v
        if by:
            d['duration_scale_by_class'] = by
        if self.method.get() != 'envelope':
            d['formant_method'] = self.method.get()
        warp = cli.parse_pairs(self.warp.get(), 'formant warp')
        if warp:
            d['formant_warp'] = warp
        eq = cli.parse_pairs(self.eq.get(), 'excitation EQ')
        if eq:
            d['excitation_eq'] = eq
        if self.name.get().strip():
            d['name'] = self.name.get().strip()
        if self.gender.get() != 'keep':
            d['gender'] = self.gender.get()
        if self.age.get() != 'keep':
            d['age'] = int(self.age.get().rsplit('(', 1)[1].rstrip(')'))
        if self.speaker.get().strip():
            d['speaker'] = self.speaker.get().strip()
        if self.style_var.get().strip():
            d['style'] = self.style_var.get().strip()
        lines = [ln.strip() for ln in self.variants_text.get().splitlines() if ln.strip() and not ln.strip().startswith('#')]
        if lines:
            d['variants'] = [parse_variant_line(ln) for ln in lines]
        if not self.keep_variants.get():
            d['keep_variants'] = False
        if not self.level_comp.get():
            d['level_compensation'] = False
        seed = int(self._num(self.seed.get(), 'seed'))
        if seed != 1:
            d['seed'] = seed
        if self._needs_extreme(d):
            d['extreme'] = True                       # saved designs record that they need extreme mode
        return d

    # ------------------------------------------------------------------ extreme values mode
    @staticmethod
    def _range_text(key: str) -> str:
        lo, hi = limit_bounds(key)
        lim = limits.get(key)
        text = '%s to %s%s' % (fmt_num(lo, 0.01), fmt_num(hi, 0.01), (' ' + lim.unit) if lim.unit and lim.unit != 'x'
                                                                       else '')
        if limits.extreme():
            text += '; normal %s to %s' % (fmt_num(lim.range.lo, 0.01), fmt_num(lim.range.hi, 0.01))
        return text

    def on_extreme(self, on: bool) -> None:
        """View > Extreme values changed: widen or narrow the spin boxes, update the badges and the preset list
        (the EXTREME presets are listed only while the mode is on). The sliders follow by themselves."""
        from ...ms import presets
        for sp, key in self.limit_spins:
            lo, hi = limit_bounds(key)
            try:
                sp.configure(from_=lo, to=hi)
            except tk.TclError:
                pass
        for b in self.badges:
            b.update_badge()
        self.preset_names = ['(none)'] + presets.names()
        self.preset_box.configure(values=self.preset_names)
        if self.preset.get() not in self.preset_names:
            self.preset.set('(none)')
            self._preset_info()
        self._invalidate()

    @staticmethod
    def _num(s: str, what: str) -> float:
        try:
            return float(str(s).replace(',', '.'))
        except ValueError:
            raise cli.CLIError('%s must be a number (got %r)' % (what, s)) from None

    def _needs_extreme(self, d: dict) -> bool:
        """True when design dict ``d`` has values past the normal ranges (or says it was made in extreme mode)."""
        from ...ms import transform
        if d.get('extreme'):
            return True
        try:
            return bool(transform.design_uses_extreme(transform.design_from_dict(d)))
        except (VoiceForgeError, TypeError, ValueError):
            return False

    def set_design(self, d: dict) -> None:
        """Set every control from a design dict (missing fields = no change). A design with values past the
        normal ranges asks to turn extreme mode on first; otherwise the sliders would clip those values."""
        from ...ms import presets
        if self._needs_extreme(d) and not limits.extreme():
            if self.app.ask_yes_no('Extreme values', 'This design uses values past the normal limits (it was made in '
                                   'extreme values mode). Turn extreme values mode on to load it as it is?\n\n'
                                   'No = load it with every value clipped to the normal range.'):
                self.app.set_extreme(True)
            else:
                self.app.set_status('design loaded with its extreme values clipped to the normal ranges')
        for k, s in self.sliders.items():
            s.set(float(d.get(k, s.default)))
        self.set_base_pitch.set(d.get('base_pitch_hz') is not None)
        if d.get('base_pitch_hz') is not None:
            self.base_pitch.set(fmt_num(float(d['base_pitch_hz']), 1))
        self.set_period.set(d.get('period_scale') is not None)
        self.period.set(fmt_num(float(d.get('period_scale') or 1.0), 0.01))
        by = d.get('duration_scale_by_class') or {}
        for cls, var in self.durations.items():
            var.set(fmt_num(float(by.get(cls, 1.0)), 0.01))
        self.method.set(d.get('formant_method') or 'envelope')
        self.warp.set(', '.join('%g:%g' % tuple(p) for p in d.get('formant_warp') or []))
        self.eq.set(', '.join('%g:%g' % tuple(p) for p in d.get('excitation_eq') or []))
        self.name.set(d.get('name') or '')
        self.gender.set(d.get('gender') or 'keep')
        age = d.get('age')
        label = next(('%s (%d)' % (k, v) for k, v in presets.TTSAGE.items() if v == age), None) if age is not None else None
        self.age.set(label or 'keep')
        self.speaker.set(d.get('speaker') or '')
        self.style_var.set(d.get('style') or '')
        self.variants_text.set('\n'.join(variant_line(v) for v in d.get('variants') or []))
        self.variants_text.text.edit_modified(False)
        self.keep_variants.set(d.get('keep_variants', True) is not False)
        self.level_comp.set(d.get('level_compensation', True) is not False)
        self.seed.set(str(d.get('seed', 1)))
        self._invalidate()

    def reset_all(self) -> None:
        self.preset.set('(none)')
        self.preset_mode = None
        self.set_design({})
        self._preset_info()

    @staticmethod
    def _preset_meta(name: str) -> Optional[dict]:
        """PRESET_INFO / EXTREME_INFO entry of a preset (None for '(none)' or an unknown name)."""
        from ...ms import presets
        return presets.PRESET_INFO.get(name) or getattr(presets, 'EXTREME_INFO', {}).get(name)

    def _preset_info(self) -> None:
        name = self.preset.get()
        info = self._preset_meta(name)
        if info is not None:
            self.preset_desc.configure(text='%s (tuned on %s)' % (info['description'], info['base'].title()))
        else:
            self.preset_desc.configure(text='No preset: every control starts at "no change".')

    def load_preset(self) -> None:
        from ...ms import presets, transform
        name = self.preset.get()
        info = self._preset_meta(name)
        if info is None:
            self.reset_all()
            return
        d = transform.design_to_dict(presets.get(name))
        default = transform.design_to_dict(transform.VoiceDesign())
        d = {k: v for k, v in d.items() if v != default.get(k)}
        self.set_design(d)
        self.preset_mode = info.get('mode')
        if self.use_preset_base.get():
            self.base.select('stock:%s' % info['base'])
        if not self.name.get():
            base_name = info['base'].title()
            self.name.set('%s %s' % (base_name, name.replace('-', ' ').title()))
        self._preset_info()
        self.app.set_status('preset %s loaded; press Preview A/B to hear it' % name)

    # ------------------------------------------------------------------ preview / keep / save
    def _invalidate(self) -> None:
        self.candidate = None
        s = getattr(self, 'sliders', {}).get('pitch_scale')
        if s is not None:                         # the UNSTABLE badge depends on the base voice and stored periods
            s._update_badge()

    def _ms_ctx(self) -> Dict[str, float]:
        """Context of the pitch slider's tier (:func:`voiceforge.ms.transform.tier_context`): the base voice's longest
        stored period and the stored-period factor, so its UNSTABLE badge says what apply_design will report."""
        from ...ms import transform
        ctx: Dict[str, float] = {}
        ref = getattr(getattr(self, 'base', None), 'ref', None)
        if ref:
            cache = self.__dict__.setdefault('_longest', {})
            if ref not in cache:
                try:
                    cache[ref] = dict(transform.tier_context(self.app.session.voice_obj(ref)))
                except Exception as e:                 # noqa: BLE001 - a badge hint, never an error
                    cache[ref] = {}
                    import logging
                    logging.getLogger('voiceforge.gui.designer').debug('tier context unavailable: %s', e)
            ctx.update(cache[ref])
        if getattr(self, 'set_period', None) is not None and self.set_period.get():
            try:
                ctx['period_scale'] = float(str(self.period.get()).replace(',', '.'))
            except ValueError:
                pass
        return ctx

    def _engine_key(self) -> str:
        label = self.engine.get()
        return next((k for k, lab in ENGINE_CHOICES if lab == label), 'auto')

    def _prepare(self):
        """(design object, design key, base ref, warnings) or None after showing the error."""
        from ...ms import transform
        ref = self.base.ref
        if not ref:
            self.app.show_error('Choose a base voice first.')
            return None
        try:
            d = self.design_dict()
            design = transform.design_from_dict(d)
            base = self.app.session.voice_obj(ref)
        except (VoiceForgeError, TypeError, ValueError) as e:
            self.app.show_exception(e, 'reading the design')
            return None
        msgs = cli.check_design(design, base.inventory.sample_rate)
        errs = [m for m in msgs if m.startswith('error')]
        if errs:
            self.app.show_error('The design cannot be applied: %s' % errs[0].replace('error: ', ''), problems=errs)
            return None
        if design.name is None:
            design.name = '%s Design' % base.name
        key = json.dumps({'ref': ref, 'd': d}, sort_keys=True, default=str)
        return design, key, ref, [m for m in msgs if not m.startswith('error')]

    @staticmethod
    def _apply_job(job, design, base):
        """The design applied to ``base`` (a voice object) in a worker: plain values only, no page."""
        from ...ms import transform
        heavy = design.formant_shift != 1.0 or design.formant_warp or design.breathiness > 0 or design.excitation_eq
        job.progress(0.05, 'applying the design%s' % (' (formant / breath edits take about half a minute)' if heavy else ''))
        v, rep = transform.apply_design(base, design, return_report=True)
        job.check()
        return v, rep

    def preview(self) -> None:
        prep = self._prepare()
        if prep is None:
            return
        design, key, ref, warnings = prep
        text = ' '.join(self.text.get().split()) or cli.DEFAULT_TEXT
        self.app.settings.preview_text = text
        engine = self._engine_key()
        variant_choice = self.variant.get()
        cand = self.candidate if self.candidate and self.candidate[1] == key else None
        base_src = self.app.session.voice_for(ref)
        base_key = json.dumps([ref, text, engine])
        cached_a = self._base_cache.get(base_key)
        base_voice = self.app.session.voice_obj(ref) if cand is None else None
        preset_mode = self.preset_mode                    # a job never captures Tk objects (worker.py)
        apply_job = self._apply_job

        def work(job):
            from ...ms.pipeline import synthesize
            if cand is not None:
                v, rep = cand[0], None
            else:
                v, rep = apply_job(job, design, base_voice)
            names = [x.get('mode_name') for x in v.variants + v.embedded_variants if x.get('mode_name')]
            variant = None
            if variant_choice in names:
                variant = variant_choice
            elif preset_mode and preset_mode != 'voice':
                cand_name = preset_mode.replace('{name}', v.name)
                if cand_name in names:
                    variant = cand_name
            job.progress(0.6, 'rendering the new voice')
            rb = synthesize(v, text, engine=engine, variant=variant)
            ra = cached_a
            if ra is None:
                job.progress(0.85, 'rendering the base voice')
                ra = synthesize(base_src, text, engine=engine)
            return v, rep, ra, rb, names, variant

        def done(res):
            v, rep, ra, rb, names, variant = res
            self.candidate = (v, key)
            self._base_cache[base_key] = ra
            self.player_a.set_clip(ra.pcm, ra.rate, '%s path, %.2f s' % (ra.engine, ra.seconds),
                                   name=self.app.session.voice_obj(ref).name)
            self.player_b.set_clip(rb.pcm, rb.rate, '%s path, %.2f s%s' % (rb.engine, rb.seconds,
                                                                        ', variant %s' % variant if variant else ''),
                                   name=v.name)
            self.variant_box.configure(values=['(the voice itself)'] + names)
            self.variant.set(variant or '(the voice itself)')
            self._show_report(v, rep, warnings, rb)
            self.app.play(rb.pcm, rb.rate)
        self.app.run_job('designing %s' % (design.name or 'voice'), work, done,
                         busy=[self.preview_btn, self.keep_btn, self.save_btn])

    def _redo_report(self) -> None:
        if self._last_report is not None:
            self._show_report(*self._last_report)

    def _show_report(self, v, rep: Optional[dict], warnings: List[str], r) -> None:
        self._last_report = (v, rep, warnings, r)
        p = self.report
        p.set('%s  %s\n' % (v.name, v.guid), 'bold')
        p.append('Base pitch %s Hz, base speed %s words per minute, %d variant(s)\n'
                 % (v.base_pitch_hz, v.base_speed_wpm, len(v.variants) + len(v.embedded_variants)))
        if rep:
            lines = report_lines(rep)
            if lines:
                p.append('What changed:\n', 'bold')
            for line in lines:
                p.append('  • %s\n' % line)
            if self.tech.get():
                p.append('Technical details:\n', 'bold')
                for line in report_detail_lines(rep):
                    p.append('  %s\n' % line, 'muted')
        for w in list(warnings) + list((rep or {}).get('warnings', [])):
            p.append('%s\n' % w, 'warn')
        tier = (rep or {}).get('tier')
        if tier and tier not in ('ok', 'outside-recommended'):
            p.append('%s: %s\n' % (badge_for_tier(tier, True) or tier.upper(), limits.TIER_HELP.get(tier, '')),
                     'err' if tier in ('unstable', 'crash') else 'warn')
        for n in r.notes:
            p.append('note: %s\n' % n, 'muted')
        p.append('Not saved yet: Keep as new voice, or Save as .vce.\n', 'muted')

    def _with_candidate(self, then) -> None:
        """Run ``then(voice)`` with an up-to-date candidate (applying the design first when needed)."""
        prep = self._prepare()
        if prep is None:
            return
        design, key, ref, warnings = prep
        if self.candidate and self.candidate[1] == key:
            then(self.candidate[0])
            return

        def done(res):
            v, rep = res
            self.candidate = (v, key)
            self._show_report(v, rep, warnings, SimpleNamespace(notes=[]))
            then(v)
        base_voice, apply_job = self.app.session.voice_obj(ref), self._apply_job
        self.app.run_job('designing %s' % design.name, lambda job: apply_job(job, design, base_voice), done,
                         busy=[self.preview_btn, self.keep_btn, self.save_btn])

    def keep(self) -> None:
        def then(v):
            e = self.app.session.add(v, 'design', base=self.base.ref)
            self.candidate = None
            self.app.set_status('%s is now open (unsaved) and is the current voice of Units, Variants, Identity and '
                                'Build' % v.name)
            self.report.append('Kept as an open voice: %s\n' % e.display(), 'ok')
        self._with_candidate(then)

    def save_vce(self) -> None:
        def then(v):
            e = self.app.session.add(v, 'design', base=self.base.ref)
            self.candidate = None
            self.app.save_entry(e, ask=True)
        self._with_candidate(then)

    def save_design(self) -> None:
        try:
            d = self.design_dict()
        except VoiceForgeError as e:
            self.app.show_exception(e, 'reading the design')
            return
        path = self.app.ask_save_file(title='Save design', defaultextension='.json', filetypes=[('Design', '*.json')],
                                      initialfile=cli.slug(d.get('name') or 'design') + '.json')
        if not path:
            return
        out = {'design': d}
        ref = self.base.ref or ''
        if ref.startswith('stock:'):
            out['base'] = ref.split(':', 1)[1]
        if self.preset_mode:
            out['mode'] = self.preset_mode
        cli.write_json(path, out)
        self.app.settings.add_recent(path, d.get('name') or 'design', 'design')
        self.app.set_status('design saved to %s' % path)

    def load_design(self, path: Optional[str] = None) -> None:
        path = path or self.app.ask_open_file(title='Load design', filetypes=[('Design', '*.json'), ('All files', '*.*')])
        if not path:
            return
        try:
            d, info = cli.design_file_info(path)
            from ...ms import transform
            transform.design_from_dict(d)
        except (VoiceForgeError, TypeError, ValueError) as e:
            self.app.show_exception(e, 'loading the design')
            return
        self.set_design(d)
        self.preset_mode = info.get('mode') if isinstance(info.get('mode'), str) else None
        base = info.get('base')
        if isinstance(base, str) and base.lower() in cli.STOCK_MS:
            self.base.select('stock:%s' % base.lower())
        self.app.set_status('design loaded from %s' % path)
