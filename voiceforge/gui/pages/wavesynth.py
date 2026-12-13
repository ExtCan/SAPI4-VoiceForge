"""Wave Synth: VoiceForge's own voice engine (round 4, item 7), a toolbox with presets.

The page, top to bottom:

1. **Voice**: a preset (Classic is the default), Open / Save a voice file (.wsv), Reset, and a line that says
   what the voice is.
2. **Text** and the Microsoft voice that reads it (Sam, Mary or Mike decide the sounds, their lengths and the
   intonation; the Wave Synth makes the sound).
3. **Toolbox**: a tab for each group of settings (:data:`voiceforge.wavesynth.GROUPS`: Sound, Voice, Pitch,
   Character, LFOs, Filter, Effects). Every setting of :data:`voiceforge.wavesynth.PARAMS` has a control with
   its help as the tooltip. A tool has a switch; changing one of its settings while it is off switches it on
   (:func:`voiceforge.wavesynth.switch_on_value`). The settings that do nothing for the way the vowels are made
   are greyed out (:func:`voiceforge.wavesynth.adjustable`). An LFO's depth slider takes the unit of what the
   LFO moves.
4. **Listen**: the line, its spectrogram, notes, and the MS Agent character for **Speak in MS Agent** (an LWV
   with lip-sync: nothing to install).

**Live in MS Agent…** makes the voice a Fantasia X voice (the Effects page, tab 2): MS Agent and any SAPI 4
program then speak with it themselves, every line, once Fantasia X is installed. A Fantasia X voice opened from
there (Edit its chain) is stored back into the same voice, keeping its name and TTSModeID.

**Speak**, **Play each change**, **Save WAV…**, **Export LWV…**, **Speak in MS Agent** and **Live in MS Agent…**
stay in view in the action bar. Every change is heard: shortly after a change of the voice (a control, a preset, a voice file,
Reset) the line is made again, and played when **Play each change** is on; Listen's **Play** makes the line again
first when the voice or the text changed. Requests made while a line is being made wait for it (one line is
made at a time). The reader's reading of the text is kept, so a change of a tool only makes the sound again.
"""
from __future__ import annotations

import json
import logging
import os
import tkinter as tk
from tkinter import ttk
from typing import Any, Dict, List, Optional, Tuple

from ...errors import VoiceForgeError
from .. import plots
from ..tooltip import tip, tip_tabs
from ..widgets import (ClipPlayer, FlowRow, ParamSlider, TextPanel, button, check, combo, fit_notebook, page_part,
                       wrap_label)
from .base import Page
from .effects import agent_characters, agent_timeout, default_character

log = logging.getLogger('voiceforge.gui.pages.wavesynth')


class _Starting:
    """Stands for the job making a line while the job is being started."""
    status = 'running'


_STARTING = _Starting()

__all__ = ['WaveSynthPage', 'HELP_TOPIC', 'DEFAULT_TEXT', 'GROUP_TIPS', 'lfo_depth_spec', 'choice_labels',
           'choice_value']

#: manual topic of this page (voiceforge/gui/manual/22-wave-synth.md)
HELP_TOPIC = 'wave-synth'

DEFAULT_TEXT = 'Hello! I am a Wave Synth voice. I can be a robot, a game console, an old man or a monster.'

#: tooltips of the toolbox tabs
GROUP_TIPS = {
    'sound': 'How the voice is made: the way the vowels are made, the wave that buzzes, the hiss, the sample rate '
             'and the bits.',
    'voice': 'Pitch, intonation, formants (head size), speed, breath and hiss level.',
    'pitch': 'How the pitch moves: smooth, whole notes or gliding; vibrato; the chip arpeggio.',
    'character': 'A voice\'s character: shaky, creaking, growling; tremolo.',
    'lfo': 'Two LFOs (slow oscillators) that move the pitch, the volume, the formants, the filter or the pulse '
           'width.',
    'filter': 'A resonant synthesizer filter: low-pass, high-pass, band-pass or notch.',
    'effects': 'Ring modulator, tin can, chorus, flanger, echo and glitch.',
}


def _ws():
    from ... import wavesynth
    return wavesynth


# =============================================================================================
# helpers (no display needed)
# =============================================================================================
def choice_labels(p: Any) -> List[str]:
    return [lab for _, lab in p.choices]


def choice_value(p: Any, label: str) -> Any:
    """The value of a choice setting from its label (the label itself when it is not one)."""
    for v, lab in p.choices:
        if lab == label:
            return v
    return label


def lfo_depth_spec(target: str) -> Tuple[float, float, float, float, str]:
    """(lo, hi, default, step, unit) of an LFO's depth slider for the target it moves."""
    unit, hi, default = _ws().LFO_DEPTH[target]
    step = 0.05 if target == 'filter' else 1.0
    return 0.0, hi, default, step, unit


# =============================================================================================
# the page
# =============================================================================================
class WaveSynthPage(Page):
    key = 'wavesynth'
    title = 'Wave Synth'
    subtitle = ('VoiceForge\'s own voice engine, made of waveforms and noises: pick a preset, change any tool '
                '(vibrato, LFOs, filter, echo...), listen, export WAV or LWV, let an MS Agent character say it, or '
                'make it a voice MS Agent speaks with live.')
    help_topic = HELP_TOPIC
    nav_tip = ('The Wave Synth, VoiceForge\'s own voice engine: robots, game consoles, vocoders, old timers and '
               'monsters, with a toolbox of voice and synthesizer tools.')

    def build(self, body: ttk.Frame) -> None:
        W = _ws()
        self.voice: Dict[str, Any] = W.default_voice()
        self.source_name = W.DEFAULT_PRESET              # the preset or the voice file the settings came from
        self.source_voice = dict(self.voice)
        self.voice_path: Optional[str] = None
        self.live_guid: Optional[str] = None              # the Fantasia X voice these settings came from
        self.line: Any = None                             # the reader's reading of the text (kept)
        self.line_key: Optional[Tuple[str, str]] = None
        self.result: Optional[Dict[str, Any]] = None      # {'pcm', 'rate', 'line', 'voice'}
        self.result_key: Optional[str] = None
        self._loading = False
        self._job: Any = None                             # the job making the line, while it runs
        self._want: Optional[Dict[str, Any]] = None       # asked meanwhile: {'play': bool, 'then': [callables]}
        self._remake_after: Optional[str] = None          # the line is made again shortly after a change
        self._read_failed: Optional[Tuple[str, str]] = None   # (text, reader) the reader could not read
        self.vars: Dict[str, tk.Variable] = {}
        self.widgets: Dict[str, Any] = {}
        body.columnconfigure(0, weight=1)
        self._build_voice_part(page_part(body, 0, 'Voice', 'Start from a preset or a voice file; save your own.',
                                         first=True))
        self._build_text_part(page_part(body, 1, 'Text', 'What the voice says, and the Microsoft voice that reads '
                                                         'it.'))
        self._build_toolbox(page_part(body, 2, 'Toolbox', 'Every setting of the voice, a tab per group. Hover over '
                                                         'any control to see what it does.'))
        self._build_listen_part(page_part(body, 3, 'Listen', 'The line as spoken, its spectrogram, and MS Agent.'))
        self._build_actions()
        self.load_voice_settings(self.voice)
        self._show_result()

    # ------------------------------------------------------------------ building
    def _build_voice_part(self, f: ttk.Frame) -> None:
        W = _ws()
        row = FlowRow(f, gap=6)
        row.grid(row=0, column=0, sticky='ew')
        row.add(ttk.Label(row, text='Preset'))
        self.preset_var = tk.StringVar(value=W.DEFAULT_PRESET)
        self.preset_box = row.add(combo(row, self.preset_var, W.preset_names(), self._preset_tip, width=18))
        self.preset_box.bind('<<ComboboxSelected>>', lambda e: self.use_preset(self.preset_var.get()))
        row.add(button(row, 'Open voice…', self.open_voice, 'Open a Wave Synth voice file (.wsv) that you saved '
                       '(Ctrl+O).'))
        row.add(button(row, 'Save voice…', self.save_voice, 'Save every setting of this voice as a voice file '
                       '(.wsv), to open again later or to share (Ctrl+S).'))
        row.add(button(row, 'Reset', self.reset_voice, 'Back to the preset or the voice file as it was opened: '
                       'every change since is undone.'))
        self.desc = wrap_label(ttk.Label(f, text='', style='Small.TLabel', justify='left'))
        self.desc.grid(row=1, column=0, sticky='ew', pady=(4, 0))
        tip(self.desc, 'Where the voice came from, how it makes its vowels, its rate and pitch, and the tools that '
                       'are on.')

    def _preset_tip(self) -> str:
        W = _ws()
        return ('Start from a preset: every setting changes to it (then change what you like). Classic is the '
                'default.\n' + '\n'.join('• %s: %s' % (n, W.describe(W.preset(n))) for n in W.preset_names()))

    def _build_text_part(self, f: ttk.Frame) -> None:
        W = _ws()
        self.text_box = TextPanel(f, self.app, height=3, readonly=False, width=40,
                                  tooltip='The text to say. Punctuation sets the pauses and the intonation; '
                                          'MS Agent shows the words in its balloon.')
        self.text_box.grid(row=0, column=0, sticky='ew')
        self.text_box.set(DEFAULT_TEXT)
        row = FlowRow(f, gap=6)
        row.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        p = W.PARAM['reader']
        row.add(ttk.Label(row, text=p.label))
        var = tk.StringVar(value=p.choice_label(p.default))
        box = row.add(combo(row, var, choice_labels(p), p.help, width=10))
        box.bind('<<ComboboxSelected>>', lambda e: self._changed('reader'))
        self.vars['reader'], self.widgets['reader'] = var, box

    def _build_toolbox(self, f: ttk.Frame) -> None:
        W = _ws()
        nb = ttk.Notebook(f)
        nb.grid(row=0, column=0, sticky='ew')
        self.notebook = nb
        self.tabs: Dict[str, ttk.Frame] = {}
        for g, title in W.GROUPS:
            tab = ttk.Frame(nb, padding=(10, 8))
            tab.columnconfigure(0, weight=1)
            nb.add(tab, text=title)
            self.tabs[g] = tab
            self._build_group(tab, g)
        tip_tabs(nb, {self.tabs[g]: GROUP_TIPS[g] for g, _ in W.GROUPS},
                 'The tools of the voice, a tab per group.')
        self._fit_notebook = fit_notebook(nb)

    def _build_group(self, tab: ttk.Frame, group: str) -> None:
        W = _ws()
        switches = set(W.TOOLS.values())
        row = 0
        for p in W.PARAMS:
            if p.group != group or p.key == 'reader':
                continue
            sub = bool(p.tool) and W.TOOLS[p.tool] != p.key
            top = 12 if (p.key in switches and row) else 1
            w = self._make_control(tab, p)
            w.grid(row=row, column=0, sticky='ew', padx=(20 if sub else 0, 0), pady=(top, 1))
            row += 1

    def _make_control(self, parent: tk.Misc, p: Any) -> tk.Misc:
        if p.kind == 'bool':
            var = tk.BooleanVar(value=bool(p.default))
            w = check(parent, p.label, var, p.help, command=lambda k=p.key: self._changed(k))
            self.vars[p.key], self.widgets[p.key] = var, w
            return w
        if p.kind == 'choice':
            fr = ttk.Frame(parent)
            fr.columnconfigure(1, weight=1)
            ttk.Label(fr, text=p.label, width=16, anchor='w').grid(row=0, column=0, sticky='w')
            var = tk.StringVar(value=p.choice_label(p.default))
            box = combo(fr, var, choice_labels(p), p.help, width=28)
            box.grid(row=0, column=1, sticky='w')
            box.bind('<<ComboboxSelected>>', lambda e, k=p.key: self._changed(k))
            self.vars[p.key], self.widgets[p.key] = var, box
            return fr
        lo, hi, default, step, unit = float(p.lo), float(p.hi), float(p.default), float(p.step), p.unit
        if p.key.endswith('_depth') and p.key.startswith('lfo'):
            lo, hi, default, step, unit = lfo_depth_spec('pitch')
        s = ParamSlider(parent, p.label, lo, hi, default, step, unit=unit, help=p.help, label_width=16,
                        on_change=lambda v, k=p.key: self._changed(k))
        self.widgets[p.key] = s
        return s

    def _build_listen_part(self, f: ttk.Frame) -> None:
        self.player = ClipPlayer(f, self.app, 'Line', 'the line')
        self.player.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        self.player.play_btn.configure(command=self.play_line)
        tip(self.player.play_btn, 'Play the line. When the voice or the text changed since it was made, it is made '
                                  'again first: you always hear the settings as they are now.')
        self.wave = tk.Canvas(f, height=120, width=240, highlightthickness=1, borderwidth=0)
        self.wave._vf_role = 'plot'
        self.wave.grid(row=1, column=0, sticky='ew')
        tip(self.wave, 'Spectrogram of the line: the voice\'s harmonics as horizontal lines (they step in whole '
                       'notes, wobble with vibrato), the hiss of s and t as grey clouds at the top.')
        self.messages = TextPanel(f, self.app, height=3, width=30, tooltip='About the last line spoken: its length, '
                                  'rate and level, and who read it.')
        self.messages.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        ag = ttk.LabelFrame(f, text='MS Agent', padding=8)
        ag.grid(row=3, column=0, sticky='ew', pady=(10, 0))
        ag.columnconfigure(0, weight=1)
        ar = FlowRow(ag, gap=6)
        ar.grid(row=0, column=0, sticky='ew')
        ar.add(ttk.Label(ar, text='Character'))
        chars = agent_characters()
        self.char_var = tk.StringVar(value=default_character(chars))
        self.char_box = ar.add(combo(ar, self.char_var, chars, 'The MS Agent character that says the line (from '
                                     'C:\\Windows\\msagent\\chars).', width=16))
        self.agent_state = wrap_label(ttk.Label(ag, text='Speak in MS Agent sends the line as an LWV lip-sync file: '
                                                         'nothing to install. The character appears on the desktop '
                                                         'and its mouth follows the words. Live in MS Agent… makes the '
                                                         'voice one MS Agent speaks with itself (Fantasia X).',
                                                style='Small.TLabel', justify='left'))
        self.agent_state.grid(row=1, column=0, sticky='ew', pady=(4, 0))

    def _build_actions(self) -> None:
        act = FlowRow(self.action_bar(), gap=6)
        act.grid(row=0, column=0, sticky='ew')
        self.speak_btn = act.add(button(act, '▶ Speak', self.speak, 'Say the text with this voice and play it. The '
                                        'first time the reader reads the text (a second or two); after that a change '
                                        'of the voice only makes the sound again.', style='Accent.TButton'))
        self.wav_btn = act.add(button(act, 'Save WAV…', self.export_wav, 'Save the line as a WAV file (speaks it '
                                      'first if the text or the voice changed).'))
        self.lwv_btn = act.add(button(act, 'Export LWV…', self.export_lwv, 'Save the line as an LWV lip-sync file: '
                                      'an MS Agent character plays it with its mouth following the words '
                                      '(Character.Speak "", "line.lwv").'))
        self.agent_btn = act.add(button(act, 'Speak in MS Agent', self.speak_in_agent, self._agent_tip))
        self.live_btn = act.add(button(act, 'Live in MS Agent…', self.live_in_agent, self._live_tip))
        self.autoplay_var = tk.BooleanVar(value=bool(getattr(self.app.settings, 'wavesynth_autoplay', True)))
        self.autoplay_chk = act.add(check(act, 'Play each change', self.autoplay_var,
                                          'On: after you change a setting, pick a preset or open a voice, the line '
                                          'is made again and played, so you hear the change at once. Off: it is '
                                          'still made again (the spectrogram shows it); press Speak or Play to '
                                          'hear it.', command=self._autoplay_changed))
        from .effects import agent_available
        ok, why = agent_available()
        if not ok:
            self.agent_btn.state(['disabled'])
            self.agent_state.configure(text='Speak in MS Agent is not available: %s. Export LWV still works.' % why)

    def _live_tip(self) -> str:
        t = ('Make this voice a Fantasia X voice, so MS Agent characters (and any SAPI 4 program) speak every line '
             'with it themselves: the reader reads, the Wave Synth speaks, the mouth follows the words. It goes to the '
             'Fantasia X voices on the Effects page, where you hear it through FantasiaX.dll (Preview voice), save '
             'FantasiaX.json and write the install script. Every setting works live; so do MS Agent\'s speed and '
             'pitch for the character and \\Pit\\ tags in the text.')
        if self.live_guid:
            t += '\nThese settings came from a Fantasia X voice: it gets them (its name and TTSModeID stay).'
        return t

    def _agent_tip(self) -> str:
        from .effects import agent_available
        ok, why = agent_available()
        base = ('Speak the line when needed and let the character say it with lip-sync (its mouth follows the '
                'words, the balloon shows them).')
        return base + ('\nNot available: %s.' % why if not ok else '')

    # ------------------------------------------------------------------ the settings
    def control_value(self, key: str) -> Any:
        W = _ws()
        p = W.PARAM[key]
        if p.kind == 'choice':
            return choice_value(p, self.vars[key].get())
        if p.kind == 'bool':
            return bool(self.vars[key].get())
        return self.widgets[key].value

    def read_voice(self) -> Dict[str, Any]:
        """The voice as the controls set it (checked)."""
        W = _ws()
        return W.validate({p.key: self.control_value(p.key) for p in W.PARAMS})

    def load_voice_settings(self, voice: Dict[str, Any]) -> None:
        """Set every control from ``voice`` (nothing is spoken)."""
        W = _ws()
        v = W.validate(voice)
        self._loading = True
        try:
            for n in (1, 2):
                self._lfo_range(n, v['lfo%d_target' % n], keep=True)
            for p in W.PARAMS:
                val = v[p.key]
                if p.kind == 'choice':
                    self.vars[p.key].set(p.choice_label(val))
                elif p.kind == 'bool':
                    self.vars[p.key].set(bool(val))
                else:
                    self.widgets[p.key].set(val)
        finally:
            self._loading = False
        self.voice = self.read_voice()
        self._update_states()

    def _lfo_range(self, n: int, target: str, keep: bool = False) -> None:
        """Give LFO ``n``'s depth slider the unit and range of ``target`` (its default value unless ``keep``)."""
        lo, hi, default, step, unit = lfo_depth_spec(target)
        s = self.widgets['lfo%d_depth' % n]
        s.set_range(lo, hi, default, step, unit)
        if not keep:
            s.set(default)

    def _changed(self, key: str) -> None:
        if self._loading:
            return
        W = _ws()
        if key.startswith('lfo') and key.endswith('_target'):
            n = int(key[3])
            self._lfo_range(n, self.control_value(key))
        p = W.PARAM[key]
        if p.tool and W.TOOLS[p.tool] != key:
            self._switch_on(p.tool)
        self.voice = self.read_voice()
        self._update_states()
        self._voice_changed()

    def _switch_on(self, tool: str) -> None:
        """One of a tool's settings changed while the tool is off: switch it on, so the change is heard."""
        W = _ws()
        key = W.TOOLS[tool]
        if W.tool_on({key: self.control_value(key)}, tool):
            return
        value = W.switch_on_value(tool)
        p = W.PARAM[key]
        if p.kind == 'choice':
            self.vars[key].set(p.choice_label(value))
            if key.startswith('lfo') and key.endswith('_target'):
                self._lfo_range(int(key[3]), value, keep=True)
            what = '%s: %s' % (p.label, p.choice_label(value))
        else:
            self.vars[key].set(True)
            what = '%s is on' % p.label
        self.app.set_status('%s (you changed one of its settings)' % what)

    def _update_states(self) -> None:
        W = _ws()
        on = W.adjustable(self.voice)
        for key, w in self.widgets.items():
            if isinstance(w, ParamSlider):
                w.set_enabled(on[key])
            else:
                w.state(['!disabled'] if on[key] else ['disabled'])
        changed = self.voice != W.validate(self.source_voice)
        self.desc.configure(text='%s%s: %s' % (self.source_name, ' (changed)' if changed else '',
                                               W.describe(self.voice)))

    def use_preset(self, name: str) -> None:
        W = _ws()
        found = W.find_preset(name)
        if found is None:
            self.app.show_error('There is no preset called %r.' % name)
            return
        v = W.preset(found)
        self.source_name, self.source_voice, self.voice_path = found, dict(v), None
        self.live_guid = None
        self.preset_var.set(found)
        self.load_voice_settings(v)
        self.app.set_status('Wave Synth preset: %s' % found)
        self._voice_changed()

    def reset_voice(self) -> None:
        self.load_voice_settings(self.source_voice)
        self._voice_changed()

    def open_voice(self) -> None:
        W = _ws()
        path = self.app.ask_open_file(title='Open a Wave Synth voice', filetypes=[('Wave Synth voice', '*.wsv'),
                                                                                  ('All files', '*.*')])
        if not path:
            return
        try:
            v, name = W.load_voice(path)
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'opening the voice file')
            return
        self.source_name, self.source_voice, self.voice_path = name, dict(v), path
        self.live_guid = None
        self.load_voice_settings(v)
        self.app.set_status('opened %s' % path)
        self._voice_changed()

    def save_voice(self) -> None:
        W = _ws()
        from ... import cli
        start = self.source_name if self.voice_path else self.source_name + ' voice'
        path = self.app.ask_save_file(title='Save the Wave Synth voice', defaultextension=W.VOICE_EXT,
                                      filetypes=[('Wave Synth voice', '*.wsv')],
                                      initialfile=cli.slug(start) + W.VOICE_EXT)
        if not path:
            return
        v = self.read_voice()
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            W.save_voice(path, v, name)
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'saving the voice file')
            return
        self.source_name, self.source_voice, self.voice_path = name, dict(v), path
        self.voice = v
        self._update_states()
        self.app.set_status('saved %s' % path)

    def open_shortcut(self) -> None:
        self.open_voice()

    def save_shortcut(self) -> None:
        self.save_voice()

    # ------------------------------------------------------------------ speaking
    def text_value(self) -> str:
        return self.text_box.get().strip()

    def _render_key(self, text: str, voice: Dict[str, Any]) -> str:
        return json.dumps([text, voice], sort_keys=True)

    def is_stale(self) -> bool:
        return self.result is None or self.result_key != self._render_key(self.text_value(), self.read_voice())

    #: a change of the voice makes the line again this many ms later (None: only Speak, Play and the exports do)
    remake_delay_ms: Optional[int] = 350

    def speak(self, then: Optional[Any] = None, play: bool = True) -> None:
        """Make the line for the voice and the text as they are set (unless the line made last still matches them),
        play it (``play``) and call ``then()``. Asked while a line is being made, it waits for that one."""
        self._request(play=play, then=then)

    def play_line(self) -> None:
        """Listen's Play: the line as the controls set it now (made again first when they changed)."""
        self._request(play=True)

    def making(self) -> bool:
        """Is a line being made?"""
        return self._job is not None and getattr(self._job, 'status', '') == 'running'

    def _request(self, play: bool = False, then: Optional[Any] = None) -> None:
        if not self.making():
            self._want = None                  # left from a line whose making was cancelled or failed
        w = self._want or {'play': False, 'then': []}
        w['play'] = w['play'] or bool(play)
        if then is not None and then not in w['then']:     # Save WAV pressed twice meanwhile: one dialog
            w['then'].append(then)
        self._want = w
        if not self.making():
            self._make()

    def _make(self) -> None:
        W = _ws()
        want, self._want = self._want, None
        if want is None:
            return
        text = self.text_value()
        if not text:
            self.app.show_error('Type something to say first (Text).')
            return
        if not self.is_stale():
            self._deliver(want)
            return
        voice = self.read_voice()
        lkey = (text, voice['reader'])
        line = self.line if self.line_key == lkey else None
        rkey = self._render_key(text, voice)

        def work(job):
            ln = line
            if ln is None:
                job.progress(None, '%s reads the text' % voice['reader'].capitalize())
                ln = W.read_line(text, voice)
            job.progress(None, 'making the sound')
            pcm, rate = W.render(ln, voice)
            return ln, pcm, rate

        def done(res) -> None:
            self._job = None
            self._read_failed = None
            ln, pcm, rate = res
            self.line, self.line_key = ln, lkey
            self.result, self.result_key = {'pcm': pcm, 'rate': rate, 'line': ln, 'voice': voice}, rkey
            self._show_result()
            if self._want is not None or self.is_stale():
                # the voice or the text changed while the line was made: make it for what is set now (what was
                # asked meanwhile is added), then play it or go on
                later = self._want or {'play': False, 'then': []}
                self._want = {'play': want['play'] or later['play'], 'then': want['then'] + later['then']}
                self._make()
                return
            self._deliver(want)

        def failed(job) -> None:
            self._job = None
            self._want = None
            if line is None and not job.cancelled:
                self._read_failed = lkey               # no more tries after each change (Speak tries again)
            if not job.cancelled:
                self.app.show_job_error(job)
        # busy from now on (a job run at once, as in the tests, calls done() before run_job returns)
        self._job = _STARTING
        try:
            job = self.app.run_job('speaking with the Wave Synth', work, done, on_error=failed)
        finally:
            if self._job is _STARTING:
                self._job = None
        if self._job is None and job.status == 'running':
            self._job = job

    def _deliver(self, want: Dict[str, Any]) -> None:
        """The line matches the controls: play it when asked, then whatever waited for it."""
        res = self.result
        if want['play'] and res is not None:
            self.app.play(res['pcm'], res['rate'])
        for fn in want['then']:
            fn()

    def _voice_changed(self) -> None:
        """The voice changed (a control, a preset, a voice file, Reset): the line is out of date. It is made again
        shortly (:attr:`remake_delay_ms`) and played when Play each change is on."""
        self._show_stale()
        if self._remake_after is not None:
            try:
                self.after_cancel(self._remake_after)
            except tk.TclError:
                pass
            self._remake_after = None
        if self.remake_delay_ms is not None:
            self._remake_after = self.after(self.remake_delay_ms, self._remake)

    def _remake(self) -> None:
        self._remake_after = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        play = bool(self.autoplay_var.get())
        text = self.text_value()
        if not text or (self.result is None and not play):
            return                              # nothing to say, or nothing made or played yet: Speak does it
        lkey = (text, self.read_voice()['reader'])
        if self._read_failed == lkey and self.line_key != lkey:
            return                              # the reader could not read it: Speak tries again
        self._request(play=play)

    def _show_stale(self) -> None:
        """Say in Listen that the line no longer matches the voice or the text (until it is made again)."""
        if self.result is not None and self.is_stale():
            self.player.set_info('out of date: %s' % ('making it again…' if self.remake_delay_ms is not None
                                                      else 'Play makes it again'))

    def _autoplay_changed(self) -> None:
        self.app.settings.wavesynth_autoplay = bool(self.autoplay_var.get())
        self.app.settings.save()

    def _show_result(self) -> None:
        from ..audio import level_dbfs
        res = self.result
        c = self.colors
        if res is None:
            self.player.set_clip(None)
            plots.draw_message(self.wave, 'press Speak', c)
            self.messages.set('')
            return
        pcm, rate, ln = res['pcm'], res['rate'], res['line']
        secs = len(pcm) / float(rate)
        self.player.set_clip(pcm, rate, info='%.1f s at %d Hz' % (secs, rate), name=self.source_name)
        plots.draw_spectrogram(self.wave, pcm, rate, c, self.app.theme.dark, max_hz=min(5000.0, rate / 2.0))
        self.messages.set('%s: %.1f s at %d Hz, peak %.1f dBFS. Read by %s: %d phones, %d words.' % (
            self.source_name, secs, rate, level_dbfs(pcm), (ln.reader or res['voice']['reader']).capitalize(),
            len(ln.phones), len(ln.words)))
        self._show_stale()

    def on_theme(self) -> None:
        self._show_result()

    def on_show(self) -> None:
        self.update_idletasks()

    def _ensure(self, then) -> bool:
        """True when the last line spoken is current; otherwise speak first and call ``then`` afterwards."""
        if self.is_stale():
            self._request(then=then)
            return False
        return True

    def export_wav(self) -> None:
        if not self._ensure(self.export_wav):
            return
        from ... import cli
        res = self.result
        path = self.app.ask_save_file(title='Save the line as a WAV file', defaultextension='.wav',
                                      filetypes=[('WAV audio', '*.wav')], initialfile=cli.slug(self.source_name)
                                      + '.wav')
        if not path:
            return
        try:
            cli.write_wav_file(path, res['pcm'], res['rate'])
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'writing the WAV file')
            return
        self.app.set_status('saved %s' % path)

    def lwv_timeline(self) -> dict:
        res = self.result
        return _ws().lwv_timeline(res['line'], res['voice'])

    def export_lwv(self) -> None:
        if not self._ensure(self.export_lwv):
            return
        from ... import cli
        from ...agent import lwv
        res = self.result
        path = self.app.ask_save_file(title='Save the line as an LWV lip-sync file', defaultextension='.lwv',
                                      filetypes=[('MS Agent lip-sync wave', '*.lwv'), ('All files', '*.*')],
                                      initialfile=cli.slug(self.source_name) + '.lwv')
        if not path:
            return
        try:
            lwv.write_lwv(path, res['pcm'], res['rate'], res['line'].balloon_text(), self.lwv_timeline())
        except (OSError, VoiceForgeError, ValueError) as e:
            self.app.show_exception(e, 'writing the LWV file')
            return
        self.app.set_status('saved %s' % path)

    def live_name(self) -> str:
        """The name a new Fantasia X voice gets from these settings: the preset or voice file, 'custom' when
        changed since."""
        W = _ws()
        changed = self.read_voice() != W.validate(self.source_voice)
        return self.source_name + (' custom' if changed else '')

    def open_live_voice(self, mode: Any) -> None:
        """Edit a Fantasia X voice made from a Wave Synth voice (the Effects page's Edit its chain): its settings
        in the controls; Live in MS Agent… stores the changes in it."""
        W = _ws()
        e = (mode.chain or [{}])[0]
        if not isinstance(e.get('voice'), dict):
            self.app.show_error('%s has only the engine\'s settings, not the Wave Synth page\'s, so the page cannot '
                                'show them.' % mode.name)
            return
        v = W.validate(e['voice'])
        self.source_name, self.source_voice, self.voice_path = mode.name, dict(v), None
        self.live_guid = mode.mode_guid
        self.load_voice_settings(v)
        self.app.set_status('editing %s: Live in MS Agent… stores your changes in it' % mode.name)
        self._voice_changed()

    def live_in_agent(self) -> None:
        """The voice live in MS Agent: a Fantasia X voice on the Effects page (added, or the one it came from
        updated), shown there with what is left to do."""
        from ... import fantasiax as FX
        voice = self.read_voice()
        eff = self.app.page('effects')
        m = eff.add_wavesynth_voice(voice, self.live_name(), self.live_guid)
        if m is None:
            return
        self.live_guid = m.mode_guid
        self.source_name, self.source_voice, self.voice_path = m.name, dict(voice), None
        self._update_states()
        self.app.show_page('effects')
        notes = []
        why = FX.wavesynth_reader_problem(m.base)
        if why:
            notes.append(why[0].upper() + why[1:] + '.')
        try:
            dll = FX.dll_path(build=False)
            if dll and not FX.dll_info(dll)['wavesynth']:
                notes.append('%s is older than the Wave Synth: rebuild it (tools\\fantasiax\\build.cmd) before you '
                             'write the install scripts.' % dll)
        except (VoiceForgeError, OSError):
            pass
        steps = ('%s is on the Fantasia X voices list. To use it in MS Agent: ▶ Preview voice (through FantasiaX.dll, '
                 'nothing installed), Save FantasiaX.json, Write install scripts…, then run Install-FantasiaX.ps1 '
                 'once as administrator. Characters use it by its TTSModeID %s.' % (m.name, m.mode_guid))
        try:
            inst = FX.installed()
            if inst and inst.get('dll') and os.path.isfile(inst['dll']) and not FX.dll_info(inst['dll'])['wavesynth']:
                steps += ' The installed Fantasia X is older than the Wave Synth: the install script replaces it.'
        except (VoiceForgeError, OSError):
            pass
        if notes:
            self.app.show_error(steps + '\n\n' + '\n'.join(notes), title='Live in MS Agent')
        self.app.set_status(steps)

    def speak_in_agent(self) -> None:
        from .effects import agent_available
        ok, why = agent_available()
        if not ok:
            self.app.show_error('MS Agent is not available: %s.' % why)
            return
        if not self._ensure(self.speak_in_agent):
            return
        from ...agent import msagent
        res = self.result
        char = self.char_var.get().strip() or 'Merlin'
        tl = self.lwv_timeline()
        pcm, rate = res['pcm'], res['rate']
        secs = len(pcm) / float(rate)

        def work(job):
            job.progress(None, '%s is speaking' % char)
            return msagent.speak(char, audio=(pcm, rate), timeline=tl, balloon=bool(tl['words']),
                                 timeout=agent_timeout(secs), cancel=lambda: job.cancelled)

        def done(r) -> None:
            if r.ok:
                self.agent_state.configure(text='%s said the line (%.1f s).' % (char, secs))
                self.app.set_status('%s said %.1f s with lip-sync' % (char, secs))
            else:
                self.app.show_error('MS Agent could not speak: %s' % (r.error or 'unknown error'),
                                    details=r.stderr or '')
        self.app.run_job('speaking in MS Agent', work, done, busy=[self.agent_btn, self.speak_btn])
