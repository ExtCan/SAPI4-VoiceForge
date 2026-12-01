"""Build & Install: check, save and install the current voice for MS Agent.

Installing a Microsoft voice means copying its .vce/.cfg next to the registered msttssyn.dll and
telling SAPI 4 to re-read its voice list (a registry value). VoiceForge writes a PowerShell script
(plus the matching uninstall script) that does exactly that when run as administrator; it never
installs on its own. "Install now" exists for an elevated VoiceForge, checks elevation, shows the
plan and asks before doing anything.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tkinter as tk
import zipfile
from tkinter import ttk
from typing import Any, Dict, List, Optional

from ... import cli, limits, paths
from ...errors import VoiceForgeError
from ..tooltip import tip
from ..widgets import FlowRow, TextPanel, VoiceChooser, button, check, combo, copy_text, is_crash_error, wrap_label
from .base import Page

__all__ = ['BuildPage', 'run_command_for']


def run_command_for(script: str) -> str:
    """The command that runs an install script from an administrator PowerShell / command prompt."""
    return 'powershell -NoProfile -ExecutionPolicy Bypass -File "%s"' % script


class BuildPage(Page):
    key = 'build'
    title = 'Build & Install'
    subtitle = 'Check the voice, save it, and install it for MS Agent with an administrator script.'
    help_topic = 'build-and-install'
    nav_tip = 'Validate and save the current voice, write its install script and get the MS Agent TTSModeID.'

    def build(self, body: ttk.Frame) -> None:
        self.plan = None
        self.script: Optional[str] = None
        self.uninstall_script: Optional[str] = None
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(2, weight=1)
        top = ttk.Frame(body)
        top.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        top.columnconfigure(1, weight=1)
        self.chooser = VoiceChooser(top, self.app, 'Voice:', 'The voice to check, save and install (the current voice).',
                                    follow_current=True, width=28)
        self.chooser.grid(row=0, column=0, sticky='w')
        self.state_label = wrap_label(ttk.Label(top, text='', style='Sub.TLabel'))
        self.state_label.grid(row=0, column=1, sticky='ew', padx=(16, 0))
        # ---- step 1 + 2: check and save
        s1 = ttk.LabelFrame(body, text='1  Check and save', padding=10)
        s1.grid(row=1, column=0, sticky='nsew', padx=(0, 10))
        b1 = FlowRow(s1)
        b1.pack(fill='x')
        b1.add(button(b1, 'Validate', self.validate, 'Check the voice against every rule the original engine relies '
                      'on. Errors would make the engine refuse or crash; warnings are advice.'))
        self.save_btn = b1.add(button(b1, 'Save .vce…', lambda: self.save(False), 'Write the voice file (.vce) and '
                                      'its variants (.cfg) wherever you like. Nothing is installed.',
                                      style='Accent.TButton'))
        b1.add(button(b1, 'Save project…', lambda: self.save(True), 'Write an editable project folder (*.vfvoice: '
                      'JSON, CSV, NPZ) that "voiceforge compile" turns back into the same voice.'))
        b1.add(button(b1, 'Export .zip…', self.export_zip, 'Write a .zip with the .vce, the .cfg and a README naming '
                      'the GUID, to give the voice to someone else.'))
        self.check_panel = TextPanel(s1, self.app, height=7, width=30, tooltip='Validation results.')
        self.check_panel.pack(fill='both', expand=True, pady=(8, 0))
        # ---- step 3: install
        s2 = ttk.LabelFrame(body, text='2  Install for MS Agent', padding=10)
        s2.grid(row=1, column=1, sticky='nsew')
        b2 = FlowRow(s2, gap=8)
        b2.pack(fill='x')
        self.include_cfg = tk.BooleanVar(value=True)
        b2.add(check(b2, 'with variants', self.include_cfg, 'Install the .cfg too, so the effect variants appear as '
                     'voices of their own.'))
        self.script_btn = b2.add(button(b2, 'Write install script…', self.write_scripts, 'Plan the install and write '
                                        'install_<name>.ps1 and uninstall_<name>.ps1 into a folder you choose. Nothing '
                                        'is installed yet.', style='Accent.TButton'))
        b2b = FlowRow(s2)
        b2b.pack(fill='x', pady=(6, 0))
        self.folder_btn = b2b.add(button(b2b, 'Open folder', self.open_folder, 'Show the folder with the scripts in '
                                                                              'Explorer.'))
        self.copy_cmd_btn = b2b.add(button(b2b, 'Copy run command', self.copy_command, 'Copy the command that runs '
                                           'the install script; paste it into PowerShell or a command prompt opened as '
                                           'administrator.'))
        self.install_btn = b2b.add(button(b2b, 'Install now (admin)…', self.install_now, 'Install directly from '
                                          'VoiceForge. Works only when VoiceForge runs as administrator; shows the '
                                          'plan and asks first. Running the script is the usual way.'))
        self.plan_panel = TextPanel(s2, self.app, height=7, mono=True, wrap='none', width=30,
                                    tooltip='The install plan: the modes SAPI 4 will list and every step the script '
                                            'performs.')
        self.plan_panel.pack(fill='both', expand=True, pady=(8, 0))
        # ---- MS Agent
        s3 = ttk.LabelFrame(body, text='3  Use it in MS Agent', padding=10)
        s3.grid(row=2, column=0, sticky='nsew', padx=(0, 10), pady=(10, 0))
        g = ttk.Frame(s3)
        g.pack(fill='x')
        g.columnconfigure(1, weight=1)
        ttk.Label(g, text='Mode:').grid(row=0, column=0, sticky='w')
        self.mode = tk.StringVar()
        self.mode_box = combo(g, self.mode, [], 'The voice itself or one of its variants: each has its own GUID for '
                              'Character.TTSModeID.', width=20)
        self.mode_box.grid(row=0, column=1, sticky='ew', padx=(6, 0))
        self.mode_box.bind('<<ComboboxSelected>>', lambda e: self._show_snippet())
        ttk.Label(g, text='TTSModeID:').grid(row=1, column=0, sticky='w', pady=(6, 0))
        self.guid_var = tk.StringVar()
        ge = ttk.Entry(g, textvariable=self.guid_var, width=38, state='readonly', font='VFMono')
        ge.grid(row=1, column=1, sticky='ew', padx=(6, 0), pady=(6, 0))
        tip(ge, 'The TTSModeID of the selected mode: Character.TTSModeID = "{...}" makes an MS Agent character speak '
                'with it (after the install).')
        self.lang = tk.StringVar(value='VBScript')
        lg = FlowRow(s3)
        lg.pack(fill='x', pady=(8, 4))
        lg.add(button(lg, 'Copy GUID', lambda: self._copy(self.guid_var.get(), 'GUID'), 'Copy the mode GUID.'))
        lg.add(ttk.Label(lg, text='Example script:'), gap=18)
        lang_box = lg.add(combo(lg, self.lang, ['VBScript', 'JScript'], 'Language of the example: save VBScript as a '
                                '.vbs file and run it with "cscript name.vbs".', width=10))
        lang_box.bind('<<ComboboxSelected>>', lambda e: self._show_snippet())
        lg.add(button(lg, 'Copy script', lambda: self._copy(self.snippet.get(), 'example script'), 'Copy the example '
                      'script.'))
        self.snippet = TextPanel(s3, self.app, height=8, mono=True, wrap='none', width=30, tooltip='Loads Merlin and '
                                 'makes him speak with this voice once it is installed (MS Agent must be installed).')
        self.snippet.pack(fill='both', expand=True)
        # ---- installed voices
        s4 = ttk.LabelFrame(body, text='Installed custom voices', padding=10)
        s4.grid(row=2, column=1, sticky='nsew', pady=(10, 0))
        s4.columnconfigure(0, weight=1)
        s4.rowconfigure(0, weight=1)
        self.installed = ttk.Treeview(s4, columns=('kind', 'status', 'modes'), show='tree headings', height=5,
                                      selectmode='browse')
        for k, lab, w in (('#0', 'Install', 110), ('kind', 'Kind', 60), ('status', 'Status', 64), ('modes', 'Modes', 90)):
            self.installed.heading(k, text=lab)
            self.installed.column(k, width=w, minwidth=min(w, 60), stretch=k in ('#0', 'modes'))
        self.installed.grid(row=0, column=0, sticky='nsew')
        tip(self.installed, 'Voices VoiceForge has installed on this computer (from its install records), and L&H '
                            'voice DLLs that differ from the originals.')
        b4 = FlowRow(s4)
        b4.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        b4.add(button(b4, 'Refresh', self.refresh_installed, 'Read the install records again.'))
        b4.add(button(b4, 'Write uninstall script…', self.write_uninstall, 'Write an administrator script that removes '
                      'the selected install and restores what it replaced.'))

    # ------------------------------------------------------------------ lifecycle
    def on_show(self) -> None:
        if self.app.session.current is None:
            try:
                self.app.session.open('mary')
            except VoiceForgeError as e:
                self.app.show_exception(e, 'opening Mary')
        self._voice_changed()
        if not self.installed.get_children():
            self.refresh_installed()

    def on_session(self, event: str) -> None:
        self._voice_changed()

    def _voice_changed(self) -> None:
        e = self.app.session.current
        self.plan = None
        self.script = self.uninstall_script = None
        self.plan_panel.set('')
        self._update_buttons()
        if e is None:
            self.state_label.configure(text='')
            return
        st = []
        if e.modified:
            st.append('unsaved changes')
        if e.vce_path:
            st.append('saved as %s' % e.vce_path)
        if cli.stock_guid_reused(e.voice):
            st.append('stock GUID: give it a new one on Identity before installing')
        self.state_label.configure(text='; '.join(st) or 'unchanged')
        modes = [(e.voice.name, e.voice.guid)]
        for r in cli._variant_rows(e.voice):
            if not r['hidden'] and r['guid']:
                modes.append((r['name'], r['guid']))
        self._modes = modes
        self.mode_box.configure(values=['%s' % m[0] for m in modes])
        self.mode.set(modes[0][0])
        self._show_snippet()

    def _update_buttons(self) -> None:
        has = self.script is not None
        for b in (self.folder_btn, self.copy_cmd_btn, self.install_btn):
            b.state(['!disabled'] if has else ['disabled'])

    def _show_snippet(self) -> None:
        from ... import install
        m = next((x for x in getattr(self, '_modes', []) if x[0] == self.mode.get()), None)
        if m is None:
            self.snippet.set('')
            return
        self.guid_var.set(m[1])
        self.snippet.set(install.ms_agent_snippet(m[1], 'jscript' if self.lang.get() == 'JScript' else 'vbscript'))

    def _copy(self, text: str, what: str) -> None:
        if text:
            copy_text(self, text)
            self.app.set_status('%s copied to the clipboard' % what)

    # ------------------------------------------------------------------ check / save
    def validate(self) -> None:
        e = self.app.session.current
        if e is None:
            return
        msgs = e.voice.validate(strict=False)
        errs = [m for m in msgs if m.startswith('error')]
        warns = [m for m in msgs if not m.startswith('error')]
        p = self.check_panel
        if not errs:
            p.set('OK: the original engine can load %s (%d warning(s)).\n' % (e.voice.name, len(warns)), 'ok')
        else:
            p.set('%d error(s): the engine would refuse or crash on this voice.\n' % len(errs), 'err')
        for m in errs:
            p.append(m + '\n', 'err')
        for m in warns:
            p.append(m + '\n', 'warn')
        if cli.stock_guid_reused(e.voice):
            p.append('This voice still has the GUID of the stock voice; it cannot be installed next to it. Tick "new '
                     'GUID" on the Identity page (or edit it once).\n', 'warn')

    def save(self, project: bool) -> None:
        e = self.app.session.current
        if e is not None:
            self.app.save_entry(e, ask=True, project=project, on_done=lambda files: self._saved(files))

    def _saved(self, files: List[str]) -> None:
        self.check_panel.append('Saved: %s\n' % ', '.join(files), 'ok')
        self._voice_changed()

    def export_zip(self) -> None:
        e = self.app.session.current
        if e is None:
            return
        v = e.voice
        errs = v.validate(strict=False)
        if errs:
            self.app.show_error('The voice has validation errors: %s' % errs[0], problems=errs)
            return
        stem = cli.slug(v.name)
        path = self.app.ask_save_file(title='Export the voice as .zip', defaultextension='.zip', initialfile=stem + '.zip',
                                      filetypes=[('Zip archive', '*.zip')])
        if not path:
            return

        def work(job):
            bio = io.BytesIO()
            with zipfile.ZipFile(bio, 'w', zipfile.ZIP_DEFLATED) as z:
                with e.lock:
                    z.writestr(stem + '.vce', v.to_vce_bytes())
                    c = v.to_cfg_bytes()
                if c is not None:
                    z.writestr(stem + '.cfg', c)
                z.writestr('README.txt', 'VoiceForge voice "%s" %s\r\nInstall it with VoiceForge (Build & Install) or '
                                         '"python -m voiceforge install %s.vce".\r\nMS Agent: Character.TTSModeID = '
                                         '"%s"\r\n' % (v.name, v.guid, stem, v.guid))
            with open(path, 'wb') as f:
                f.write(bio.getvalue())
            return path
        self.app.run_job('exporting %s' % v.name, work, lambda p: self.app.set_status('exported %s' % p))

    # ------------------------------------------------------------------ install
    def write_scripts(self) -> None:
        from ... import install
        e = self.app.session.current
        if e is None:
            return
        v = e.voice
        if cli.stock_guid_reused(v):
            self.app.show_error('%s carries the GUID of the installed stock voice. Give it a new GUID on the Identity '
                                'page (or design a new voice) first.' % v.name)
            return
        errs = v.validate(strict=False)
        if errs:
            self.app.show_error('The voice has validation errors: %s' % errs[0], problems=errs)
            return
        default = os.path.join(paths.work_dir(), 'scripts')
        folder = self.app.ask_directory(title='Folder for the install scripts', initialdir=default) or None
        if folder is None:
            return
        cfg = None if self.include_cfg.get() else False
        self._plan_scripts(e, folder, cfg, 0)

    def _plan_scripts(self, e, folder: str, cfg: Any, confirm_crash: int) -> None:
        """Plan the install and write the scripts. A plan refused only because of values known to crash the
        engine is made again after two explicit confirmations (``confirm_crash=2``)."""
        from ... import install
        v = e.voice
        stem = cli.slug(v.name)

        def work(job):
            with e.lock:
                if confirm_crash:
                    plan = install.plan_install_ms(v, cfg=cfg, confirm_crash=confirm_crash)
                else:
                    plan = install.plan_install_ms(v, cfg=cfg)
            res: Dict[str, Any] = {'plan': plan}
            if plan.ok:
                os.makedirs(folder, exist_ok=True)
                res['script'] = install.write_install_script(plan, os.path.join(folder, 'install_%s.ps1' % stem))
                res['uninstall'] = install.write_uninstall_script(plan, os.path.join(folder, 'uninstall_%s.ps1' % stem))
            return res

        def done(res):
            plan = res['plan']
            self.plan = plan
            self.plan_panel.set(plan.describe() + '\n')
            crash = [m for m in plan.errors if is_crash_error(m)]
            if not plan.ok and crash and len(crash) == len(plan.errors) and not confirm_crash:
                if self.app.confirm_crash(v.name, crash):           # ROADMAP D.3: two explicit confirmations
                    self._plan_scripts(e, folder, cfg, limits.CRASH_CONFIRMATIONS)
                    return
            if not plan.ok:
                self.plan_panel.append('\nThe plan has errors, so no script was written.\n', 'err')
                self.script = None
            else:
                self.script, self.uninstall_script = res['script'], res['uninstall']
                self.plan_panel.append('\nWrote %s\n  and %s\n' % (self.script, self.uninstall_script), 'ok')
                self.plan_panel.append('Run as administrator:\n  %s\nThen restart programs that use MS Agent.\n'
                                       % run_command_for(self.script), 'bold')
            self._update_buttons()
        self.app.run_job('planning the install', work, done, busy=[self.script_btn])

    def open_folder(self) -> None:
        if not self.script:
            return
        folder = os.path.dirname(self.script)
        if sys.platform == 'win32':
            os.startfile(folder)                                 # type: ignore[attr-defined]
        else:
            subprocess.Popen(['xdg-open', folder])

    def copy_command(self) -> None:
        if self.script:
            self._copy(run_command_for(self.script), 'run command')

    def install_now(self) -> None:
        from ... import install
        if self.plan is None or not self.plan.ok:
            self.app.show_error('Write the install script first: it makes and checks the plan.')
            return
        if not install.is_elevated():
            self.app.info('Administrator rights needed',
                          'VoiceForge is not running as administrator, so it cannot install into the engine folder.\n\n'
                          'Run the install script instead: open PowerShell as administrator and run\n\n%s\n\n'
                          '(Copy run command puts this on the clipboard.)' % run_command_for(self.script or ''))
            return
        if not self.app.ask_yes_no('Install now?', 'This changes system folders and the SAPI 4 registry setting:\n\n'
                                   '%s\n\nInstall now?' % self.plan.describe()):
            return
        plan = self.plan

        def done(log_lines):
            self.plan_panel.append('\nInstalled:\n%s\nRestart programs that use MS Agent.\n' % '\n'.join(log_lines), 'ok')
            self.refresh_installed()
        self.app.run_job('installing', lambda job: install.apply(plan, confirm=True), done, cancellable=False,
                         busy=[self.install_btn])

    def refresh_installed(self) -> None:
        def work(job):
            from ... import install
            return install.list_custom_installed()

        def done(items):
            self.installed.delete(*self.installed.get_children())
            if not items:
                self.installed.insert('', 'end', iid='none', text='(none yet)', values=('', '', 'install a voice with '
                                                                                         'the script above'))
            for c in items:
                self.installed.insert('', 'end', iid=c['id'], text=c['id'],
                                      values=(c.get('kind', ''), c.get('status', ''),
                                              ', '.join(m.get('name') or '?' for m in c.get('modes') or [])))
        self.app.run_job('reading install records', work, done, cancellable=False,
                         on_error=lambda job: self.app.set_status('install records unavailable: %s' % job.error))

    def write_uninstall(self) -> None:
        from ... import install
        sel = self.installed.selection()
        if not sel or sel[0] == 'none':
            self.app.set_status('select an installed voice first')
            return
        item = sel[0]
        folder = self.app.ask_directory(title='Folder for the uninstall script',
                                        initialdir=os.path.join(paths.work_dir(), 'scripts'))
        if not folder:
            return

        kind = self.installed.set(item, 'kind')

        def work(job):
            if kind == 'lh-voice':                       # ids look like lh-eng-male
                plan = install.plan_restore_lh(item[3:] if item.startswith('lh-') else item)
            else:
                plan = install.plan_uninstall_ms(item)
            if not plan.ok:
                return plan, None
            return plan, install.write_install_script(plan, os.path.join(folder, 'uninstall_%s.ps1' % cli.slug(item)))

        def done(res):
            plan, path = res
            self.plan_panel.set(plan.describe() + '\n')
            if path:
                self.plan_panel.append('\nWrote %s\nRun as administrator:\n  %s\n' % (path, run_command_for(path)), 'ok')
            else:
                self.plan_panel.append('\nThe plan has errors; no script was written.\n', 'err')
        self.app.run_job('planning the uninstall', work, done)
