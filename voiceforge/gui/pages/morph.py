"""Morph: blend two Microsoft voices that share their unit tree into a new voice (ROADMAP B2; ARCHITECTURE 14).

Mary and Mike (and every voice designed from them) choose their sound units with the same decision
tree, so unit #k is the same sound in both. :func:`voiceforge.ms.morph.morph` aligns every unit's
frames and blends the spectra (LSFs), loudness, pitch periods and excitation, retrains the codebooks
and writes a voice the original engine loads. Sam has a tree of his own: his unit #k is a different
sound, so he cannot be blended this way (the page says why for any pair it refuses).

The page: pick voice A and voice B (the compatibility check runs at once), set the blend t (0 = A,
1 = B; extreme mode allows -0.5..1.5, i.e. caricatures past either voice), listen to A, B and the
morph, then build it (45-60 s in a worker, with progress and cancel) and hand it to Build & Install
(the morph becomes an open, unsaved voice there) or save the .vce directly.
"""
from __future__ import annotations

import logging
import math
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

from ... import cli, limits
from ...errors import VoiceForgeError
from ..widgets import ClipPlayer, FlowRow, ParamSlider, TextPanel, VoiceChooser, button, check, entry, wrap_label
from .base import Page

log = logging.getLogger('voiceforge.gui.morph')

__all__ = ['MorphPage', 'WHY_NOT_SAM', 'EXTRAPOLATION_NOTE', 'share_text', 'compat_summary']

DEFAULT_TEXT = 'Good morning! I am somewhere in between the two of them.'

WHY_NOT_SAM = (
    'Why can Sam not be blended with Mary or Mike? A Microsoft voice picks its recorded sound units with a decision '
    'tree (the TreeImage) over its phone set (the PhoneFile). Mary and Mike share one tree, so unit #k is the same '
    'sound in both, and the morph blends them unit by unit, frame by frame. Sam has a tree of his own (and 3365 units '
    'instead of 3333): his unit #k is a different sound, so blending would mix unrelated sounds. To move Sam towards '
    'another voice, use the Designer (pitch, formants, breathiness) or Adapt (your recordings).')

EXTRAPOLATION_NOTE = (
    'Past the voices (t below 0 or above 1) the morph extrapolates: a caricature rather than a new person. Measured on '
    'Mary and Mike at t = 1.5: about 45 % of the loud frames stay periodic (Mike: 69 %), so it sounds rougher and '
    'partly breathy, but the pitch stays steady and nothing clips; it reaches only about half of the requested '
    'distance past the voice. Preview it before you use it.')


def share_text(a: str, b: str, t: float) -> str:
    """'Mary 50 % + Mike 50 %' for blend ``t`` (or a caricature description outside 0..1)."""
    t = float(t)
    if t < 0:
        return 'past %s, away from %s (caricature, %d %%)' % (a, b, round(-100 * t))
    if t > 1:
        return 'past %s, away from %s (caricature, %d %%)' % (b, a, round(100 * (t - 1)))
    return '%s %d %% + %s %d %%' % (a, round(100 * (1 - t)), b, round(100 * t))


def compat_summary(a: Any, b: Any, problems: List[str]) -> Tuple[bool, str]:
    """(compatible, one-paragraph explanation) for voices ``a`` and ``b``."""
    if not problems:
        if a is b or (getattr(a, 'guid', None) and getattr(a, 'guid', None) == getattr(b, 'guid', None)):
            return True, ('Both sides are %s: the morph would sound like %s at every blend. Pick a different voice B.'
                          % (a.name, a.name))
        return True, ('%s and %s can be blended: they share the decision tree and the phone set, so every sound unit '
                      'means the same sound in both.' % (a.name, b.name))
    return False, ('%s and %s cannot be blended: %s.' % (a.name, b.name, problems[0])
                   + (' Also: %s.' % '; '.join(problems[1:]) if len(problems) > 1 else ''))


class MorphPage(Page):
    key = 'morph'
    title = 'Morph'
    subtitle = 'Blend two voices that share their sound units, such as Mary and Mike, into a new voice in between.'
    help_topic = 'morph'
    nav_tip = 'Blend two Microsoft voices that share their unit tree (Mary and Mike, and voices made from them).'

    def build(self, body: ttk.Frame) -> None:
        from ...ms import morph as M
        P = M.PARAMS
        self.result: Optional[Dict[str, Any]] = None
        self.compatible = False
        self._name_auto = True
        self._voices: Tuple[Any, Any] = (None, None)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        # ---- the two voices
        top = FlowRow(body, gap=12)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        self.chooser_a = top.add(VoiceChooser(top, self.app, 'Voice A:', 'The voice at blend 0. Mary, Mike or a voice '
                                              'designed from either of them (they share one sound-unit tree).',
                                              follow_current=False, on_change=lambda r: self.check_voices(), width=22))
        top.add(button(top, 'Swap', self.swap, 'Swap voice A and voice B.', width=6))
        self.chooser_b = top.add(VoiceChooser(top, self.app, 'Voice B:', 'The voice at blend 1. It must share voice A\'s '
                                              'sound-unit tree: Mary and Mike do, Sam does not.',
                                              follow_current=False, on_change=lambda r: self.check_voices(), width=22))
        try:
            self.chooser_a.select('stock:mary')
            self.chooser_b.select('stock:mike')
        except VoiceForgeError:
            pass
        self.banner = wrap_label(ttk.Label(body, text='', style='Sub.TLabel'))
        self.banner.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        # ---- left: blend + listen
        left = ttk.Frame(body)
        left.grid(row=2, column=0, sticky='nsew', padx=(0, 14))
        left.columnconfigure(0, weight=1)
        s1 = ttk.LabelFrame(left, text='1  Blend', padding=10)
        s1.grid(row=0, column=0, sticky='ew')
        s1.columnconfigure(0, weight=1)
        d = P['t']
        self.t = ParamSlider(s1, 'Blend t', float(d['min']), float(d['max']), float(d['default']), 0.01, '',
                             d['help'].rstrip('.'), rec=(0.0, 1.0), ext=(float(d['extreme_min']), float(d['extreme_max'])),
                             example='0.5 = half way; 0.25 = mostly voice A', on_change=lambda v: self._t_changed(),
                             label_width=11)
        self.t.grid(row=0, column=0, sticky='ew')
        self.share = ttk.Label(s1, text='', style='Sub.TLabel')
        self.share.grid(row=1, column=0, sticky='w', pady=(2, 6))
        nf = ttk.Frame(s1)
        nf.grid(row=2, column=0, sticky='ew')
        nf.columnconfigure(1, weight=1)
        ttk.Label(nf, text='Name:').grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.name = tk.StringVar()
        ne = entry(nf, self.name, 'Name of the new voice (what SAPI and MS Agent list). It follows the voices and the '
                   'blend until you type your own.', width=18)
        ne.grid(row=0, column=1, sticky='ew')
        ne.bind('<Key>', lambda e: self._name_typed(), add='+')
        d = P['iters']
        self.iters = ParamSlider(s1, 'Training', float(d['min']), float(d['max']), float(d['default']), 1.0,
                                 'passes', d['help'].rstrip('.'), rec=(4.0, 12.0), label_width=11)
        self.iters.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        opts = FlowRow(s1, gap=12)
        opts.grid(row=4, column=0, sticky='ew', pady=(4, 0))
        self.keep_variants = tk.BooleanVar(value=bool(P['keep_variants']['default']))
        opts.add(check(opts, 'keep effect variants', self.keep_variants, P['keep_variants']['help']))
        self.exact_ends = tk.BooleanVar(value=bool(P['exact_endpoints']['default']))
        opts.add(check(opts, 'exact at 0 and 1', self.exact_ends, P['exact_endpoints']['help']))
        self.extreme_note = wrap_label(ttk.Label(s1, text='', style='Warn.TLabel'))
        self.extreme_note.grid(row=5, column=0, sticky='ew', pady=(4, 0))
        s2 = ttk.LabelFrame(left, text='2  Listen and build', padding=10)
        s2.grid(row=1, column=0, sticky='ew', pady=(10, 0))
        s2.columnconfigure(0, weight=1)
        tf = ttk.Frame(s2)
        tf.grid(row=0, column=0, sticky='ew')
        tf.columnconfigure(1, weight=1)
        ttk.Label(tf, text='Say:').grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.text = tk.StringVar(value=DEFAULT_TEXT)
        entry(tf, self.text, 'The sentence the previews say.', width=20).grid(row=0, column=1, sticky='ew')
        self.p_a = ClipPlayer(s2, self.app, 'A', 'voice A saying the sentence')
        self.p_a.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        self.p_m = ClipPlayer(s2, self.app, 'Morph', 'the morph saying the sentence', style='Accent.TButton')
        self.p_m.grid(row=2, column=0, sticky='ew')
        self.p_b = ClipPlayer(s2, self.app, 'B', 'voice B saying the sentence')
        self.p_b.grid(row=3, column=0, sticky='ew')
        bar = FlowRow(s2, gap=6)
        bar.grid(row=4, column=0, sticky='ew', pady=(8, 0))
        self.preview_btn = bar.add(button(bar, 'Preview A and B', self.preview_ab, 'Render voice A and voice B saying the '
                                          'sentence (a second or two each).'))
        self.build_btn = bar.add(button(bar, 'Build the morph', self.build_morph, 'Blend the two voices at t and render '
                                        'the sentence with the result. Takes about a minute (Cancel in the status '
                                        'bar stops it); blends 0 and 1 are instant copies.', style='Accent.TButton'))
        # ---- right: use it + why
        right = ttk.Frame(body)
        right.grid(row=2, column=1, sticky='nsew')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        s3 = ttk.LabelFrame(right, text='3  Use it', padding=10)
        s3.grid(row=0, column=0, sticky='ew')
        s3.columnconfigure(0, weight=1)
        ub = FlowRow(s3, gap=6)
        ub.grid(row=0, column=0, sticky='ew')
        self.handoff_btn = ub.add(button(ub, 'Open in Build & Install →', self.to_build, 'Open the morph as a voice of '
                                         'its own and go to Build & Install to check, save and install it for MS '
                                         'Agent.', style='Accent.TButton'))
        self.save_btn = ub.add(button(ub, 'Save .vce…', self.save_vce, 'Save the morph as a .vce voice file now (it is '
                                      'also opened as a voice).'))
        self.report = TextPanel(s3, self.app, height=7, width=28, tooltip='What the morph did: units blended, time '
                                'taken, the new base pitch and how much the codec lost while re-coding the blend.')
        self.report.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        self.report.set('Nothing built yet. Choose two voices, set the blend and press Build the morph.', 'muted')
        why = ttk.LabelFrame(right, text='Which voices can be blended?', padding=10)
        why.grid(row=1, column=0, sticky='nsew', pady=(10, 0))
        why.columnconfigure(0, weight=1)
        wrap_label(ttk.Label(why, text=WHY_NOT_SAM, style='Small.TLabel', justify='left')).grid(row=0, column=0,
                                                                                               sticky='ew')
        self._t_changed()
        self._update_buttons()

    # ------------------------------------------------------------------ hooks
    def on_show(self) -> None:
        self.check_voices()

    def on_extreme(self, on: bool) -> None:
        self._t_changed()

    def on_session(self, event: str) -> None:
        if event == 'voices':
            self.check_voices(quiet=True)

    # ------------------------------------------------------------------ voices
    def _voice(self, chooser: VoiceChooser) -> Any:
        ref = chooser.ref
        if not ref:
            raise VoiceForgeError('choose a voice')
        return self.app.session.voice_obj(ref)

    def swap(self) -> None:
        a, b = self.chooser_a.ref, self.chooser_b.ref
        if a and b:
            self.chooser_a.select(b)
            self.chooser_b.select(a)
            self.check_voices()

    def check_voices(self, quiet: bool = False) -> bool:
        """Check that voice A and voice B can be blended; show why not."""
        from ...ms import morph as M
        try:
            a, b = self._voice(self.chooser_a), self._voice(self.chooser_b)
        except Exception as e:                           # noqa: BLE001 - e.g. the pack is missing
            self.compatible = False
            self._voices = (None, None)
            self.banner.configure(text='The voices cannot be loaded: %s' % cli._error_text(e), style='Err.TLabel')
            self._update_buttons()
            return False
        changed = (a, b) != self._voices
        self._voices = (a, b)
        ok, text = compat_summary(a, b, M.compatibility_problems(a, b))
        self.compatible = ok
        self.banner.configure(text=('✓ ' if ok else '✗ ') + text, style='Ok.TLabel' if ok else 'Err.TLabel')
        if changed:
            self._invalidate(keep_ab=False)
        self._t_changed()
        self._update_buttons()
        return ok

    # ------------------------------------------------------------------ blend
    def _name_typed(self) -> None:
        self.after_idle(lambda: setattr(self, '_name_auto', not self.name.get().strip()))

    def _t_changed(self) -> None:
        from ...ms import morph as M
        t = float(self.t.value)
        a, b = self._voices
        an = a.name if a is not None else 'A'
        bn = b.name if b is not None else 'B'
        self.share.configure(text=share_text(an, bn, t))
        if self._name_auto and a is not None and b is not None:
            self.name.set(M.morph_name(a, b, t))
        outside = not 0.0 <= t <= 1.0
        self.extreme_note.configure(text=EXTRAPOLATION_NOTE if outside else '')
        if self.result is not None and abs(self.result['t'] - t) > 1e-9:
            self.p_m.set_clip(None, info='blend changed: build again')
        self._update_buttons()

    def _invalidate(self, keep_ab: bool = True) -> None:
        self.result = None
        self.p_m.set_clip(None)
        if not keep_ab:
            self.p_a.set_clip(None)
            self.p_b.set_clip(None)

    def _update_buttons(self) -> None:
        if not hasattr(self, 'handoff_btn'):
            return
        self.build_btn.state(['!disabled'] if self.compatible else ['disabled'])
        for btn in (self.handoff_btn, self.save_btn):
            btn.state(['!disabled'] if self.result is not None else ['disabled'])
        self.preview_btn.state(['!disabled'] if self._voices[0] is not None else ['disabled'])

    def _sources(self) -> Tuple[Any, Any]:
        return (self.app.session.voice_for(self.chooser_a.ref), self.app.session.voice_for(self.chooser_b.ref))

    def preview_ab(self) -> None:
        text = ' '.join(self.text.get().split())
        if not text:
            self.app.show_error('Type a sentence for the previews.')
            return
        try:
            sa, sb = self._sources()
            a, b = self._voices
        except VoiceForgeError as e:
            self.app.show_exception(e, 'choosing the voices')
            return
        if a is None:
            return

        def work(job):
            from ...ms.pipeline import synthesize
            job.progress(0.1, 'voice A')
            ra = synthesize(sa, text, engine='auto')
            job.progress(0.55, 'voice B')
            rb = synthesize(sb, text, engine='auto')
            return ra, rb

        def done(res) -> None:
            ra, rb = res
            self.p_a.set_clip(ra.pcm, ra.rate, '%s · %s path' % (a.name, ra.engine), name=a.name)
            self.p_b.set_clip(rb.pcm, rb.rate, '%s · %s path' % (b.name, rb.engine), name=b.name)
            self.app.play(ra.pcm, ra.rate)
        self.app.run_job('previewing voice A and voice B', work, done, busy=[self.preview_btn])

    def build_morph(self) -> None:
        from ...ms import morph as M
        if not self.check_voices():
            self.app.show_error(self.banner.cget('text').lstrip('✗ '))
            return
        a, b = self._voices
        t = float(self.t.value)
        extreme = limits.extreme()
        if not math.isfinite(t) or not (-0.5 <= t <= 1.5) or (not extreme and not 0.0 <= t <= 1.0):
            self.app.show_error('The blend must be between 0 and 1 (-0.5 to 1.5 in extreme mode).')
            return
        name = self.name.get().strip() or M.morph_name(a, b, t)
        why = cli.identity_problem('name', name)
        if why:
            self.app.show_error(why)
            return
        iters = int(round(self.iters.value))
        keep, exact = bool(self.keep_variants.get()), bool(self.exact_ends.get())
        text = ' '.join(self.text.get().split())

        def work(job):
            from ...ms.pipeline import synthesize
            job.progress(0.0, 'blending %s and %s' % (a.name, b.name))
            v, rep = M.morph(a, b, t, name, iters=iters, keep_variants=keep, exact_endpoints=exact, extreme=extreme,
                             progress=lambda f, m: job.progress(0.92 * f, m), cancel=lambda: job.cancelled,
                             return_report=True)
            job.check()
            r = None
            if text:
                job.progress(0.94, 'the morph says the sentence')
                r = synthesize(v, text, engine='auto')
            return v, rep, r

        def done(res) -> None:
            v, rep, r = res
            self.result = {'t': t, 'voice': v, 'report': rep, 'entry': None, 'a': a, 'b': b, 'saved': None}
            if r is not None:
                self.p_m.set_clip(r.pcm, r.rate, '%s · %s path' % (v.name, r.engine), name=v.name)
                self.app.play(r.pcm, r.rate)
            self._show_report(v, rep)
            self._update_buttons()
            self.app.set_status('Built %s. Listen, then open it in Build & Install.' % v.name)
        self.app.run_job('morphing %s' % name, work, done, busy=[self.build_btn])

    def _show_report(self, v: Any, rep: Any, saved: Optional[str] = None) -> None:
        d = rep.to_dict() if hasattr(rep, 'to_dict') else dict(rep or {})
        self.report.set('%s\n' % v.name, 'bold')
        self.report.append('%s · base pitch %s Hz · %s\n' % (share_text(d.get('a', 'A'), d.get('b', 'B'), d.get('t', 0)),
                                                             d.get('base_pitch_hz', v.base_pitch_hz), v.guid))
        if d.get('shortcut'):
            self.report.append('An exact copy of the nearer voice (blend 0 or 1), renamed with a new GUID.\n', 'ok')
        else:
            secs = d.get('seconds')
            self.report.append('%s units blended%s.\n' % (d.get('units', '?'), ' in %.0f s' % secs if secs else ''))
            lsf, snr = d.get('lsf_rms_hz'), d.get('exc_snr_db')
            if lsf is not None and snr is not None:
                self.report.append('Re-coding loss: spectrum %.0f Hz RMS, excitation SNR %.1f dB (normal for this codec; '
                                   'about 4 dB half way, 9-10 dB at 0.25 / 0.75).\n' % (lsf, snr), 'muted')
        for n in d.get('notes') or []:
            self.report.append('%s\n' % n, 'warn')
        if not 0.0 <= float(d.get('t', 0.5)) <= 1.0:
            self.report.append('Extrapolated: expect a rougher, partly unvoiced sound.\n', 'warn')
        if saved:
            self.report.append('Saved as %s.\n' % saved, 'ok')
        else:
            self.report.append('Not saved yet: Open in Build & Install or Save .vce.\n', 'muted')
        self.report.text.see('1.0')

    # ------------------------------------------------------------------ hand-off
    def _entry(self):
        if self.result is None:
            self.app.show_error('Build the morph first.')
            return None
        e = self.result.get('entry')
        if e is None or e.id not in self.app.session.entries:
            a_ref = self.chooser_a.ref
            e = self.app.session.add(self.result['voice'], 'morph', base=a_ref, make_current=True)
            self.result['entry'] = e
        else:
            self.app.session.set_current(e.id)
        return e

    def to_build(self) -> None:
        e = self._entry()
        if e is None:
            return
        self.app.show_page('build')
        if e.modified:
            self.app.set_status('%s is open (unsaved). Validate, save and install it here.' % e.voice.name)
        else:
            self.app.set_status('%s is open (saved as %s). Validate and install it here.'
                                % (e.voice.name, e.vce_path or e.project_path or 'a file'))

    def save_vce(self) -> None:
        e = self._entry()
        if e is None:
            return
        result = self.result

        def saved(files: List[str]) -> None:
            if result is not None and result is self.result and files:
                result['saved'] = files[0]
                self._show_report(result['voice'], result['report'], saved=files[0])
        self.app.save_entry(e, ask=True, on_done=saved)
