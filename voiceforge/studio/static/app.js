/* VoiceForge Studio front end: vanilla JS, no dependencies, works offline.
 * Talks to the JSON API of voiceforge/studio/server.py. Slow actions are background tasks that are
 * polled (/api/tasks/<id>). Every request carries the per-run token from the page's <meta>. */
'use strict';

const TOKEN = (document.querySelector('meta[name="vf-token"]') || {}).content || '';
const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));

const state = {
  status: null, current: null, detail: null, voices: [], presets: [], schema: null, effects: null,
  lhMeta: null, lh: null, units: { q: '', offset: 0, limit: 200, total: 0, unit: null },
  take: null, prompts: [], designDefaults: null,
};

/* ------------------------------------------------------------------ API */
class ApiError extends Error {
  constructor(msg, problems, status) { super(msg); this.problems = problems || []; this.status = status; }
}

async function api(method, path, body) {
  const opt = { method, headers: { 'X-VoiceForge-Token': TOKEN } };
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  let res;
  try { res = await fetch(path, opt); } catch (e) { throw new ApiError('the Studio server is not reachable (was it stopped?)'); }
  let data = null, parsed = true;
  try { data = await res.json(); } catch (e) { data = null; parsed = false; }
  if (!res.ok) throw new ApiError((data && data.error) || ('HTTP ' + res.status), data && data.problems, res.status);
  if (!parsed || data === null || typeof data !== 'object') throw new ApiError('bad response from the server (not a JSON object): reload the page and try again', [], res.status);
  return data;
}
const GET = p => api('GET', p);
const POST = (p, b) => api('POST', p, b || {});
const DEL = p => api('DELETE', p);
const withToken = p => p + (p.includes('?') ? '&' : '?') + 't=' + encodeURIComponent(TOKEN);
const audioUrl = aid => withToken('/api/audio/' + aid);

/* Run a background task: POST returns {task}; poll until done, drive a progress bar. */
async function runTask(startPromise, host, label) {
  const start = await startPromise;
  const tid = start.task;
  const bar = progressBar(host, label);
  const tray = trayItem(label);
  try {
    for (;;) {
      await sleep(400);
      const t = await GET('/api/tasks/' + tid);
      bar.set(t.progress, t.message); tray.set(t.progress, t.message);
      if (t.status === 'done') return t.result;
      if (t.status === 'error') throw new ApiError(t.error, t.problems);
    }
  } finally { bar.remove(); tray.remove(); }
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

/* ------------------------------------------------------------------ DOM helpers */
function el(tag, attrs, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(e.dataset, v);
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return e;
}
function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); return node; }
function fmt(x, d) {
  if (x === null || x === undefined || x === '') return '-';
  if (typeof x === 'number') return Number.isInteger(x) ? String(x) : x.toFixed(d === undefined ? 2 : d);
  return String(x);
}
function msg(host, text, kind, problems) {
  if (typeof host === 'string') host = $(host);
  clear(host);
  if (!text) return;
  host.className = 'msg ' + (kind || 'info');
  host.append(el('p', { text }));
  if (problems && problems.length) {
    const ul = el('ul');
    problems.slice(0, 12).forEach(p => ul.append(el('li', { text: p })));
    if (problems.length > 12) ul.append(el('li', { text: '... ' + (problems.length - 12) + ' more' }));
    host.append(ul);
  }
}
function fail(host, e) { msg(host, e.message || String(e), 'error', e.problems); }
function toast(text, kind) {
  const t = $('#toast');
  t.textContent = text; t.className = 'toast show ' + (kind || '');
  clearTimeout(toast._t); toast._t = setTimeout(() => { t.className = 'toast'; }, 3800);
}
function progressBar(host, label) {
  if (typeof host === 'string') host = $(host);
  const fill = el('div', { class: 'fill' });
  const text = el('span', { class: 'ptext', text: label || 'working...' });
  const bar = el('div', { class: 'progress', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-label': label || 'progress' },
    el('div', { class: 'track' }, fill), text);
  if (host) host.append(bar);
  return {
    set(p, m) { fill.style.width = Math.round(100 * (p || 0)) + '%'; bar.setAttribute('aria-valuenow', String(Math.round(100 * (p || 0)))); if (m) text.textContent = (label ? label + ': ' : '') + m; },
    remove() { bar.remove(); },
  };
}
function trayItem(label) {
  const fill = el('div', { class: 'fill' });
  const item = el('div', { class: 'task' }, el('span', { text: label }), el('div', { class: 'track' }, fill));
  $('#tasks').append(item);
  return { set(p) { fill.style.width = Math.round(100 * (p || 0)) + '%'; }, remove() { item.remove(); } };
}
function busy(btn, on) { if (!btn) return; btn.disabled = !!on; btn.classList.toggle('busy', !!on); }
async function guarded(btn, host, fn) {
  busy(btn, true);
  try { return await fn(); } catch (e) { fail(host, e); return undefined; } finally { busy(btn, false); }
}
function player(aid, label, name) {
  const a = el('audio', { controls: true, preload: 'auto', src: audioUrl(aid) });
  return el('div', { class: 'player' }, el('span', { class: 'plabel', text: label }), a,
    el('a', { href: audioUrl(aid), download: name || (label || 'audio') + '.wav', class: 'dl', text: 'WAV' }));
}
function abPlayers(host, a, b) {
  const pa = player(a.aid, a.label, a.name), pb = player(b.aid, b.label, b.name);
  const sw = el('button', { type: 'button', class: 'ab', text: 'A/B switch' });
  const audA = $('audio', pa), audB = $('audio', pb);
  sw.addEventListener('click', () => {
    const playing = !audA.paused ? audA : (!audB.paused ? audB : null);
    if (!playing) { audA.play(); return; }
    const other = playing === audA ? audB : audA;
    const t = playing.currentTime; playing.pause();
    other.currentTime = Math.min(t, (other.duration || t)); other.play();
  });
  host.append(el('div', { class: 'abbox' }, pa, pb, sw));
}
function download(path) {
  const a = el('a', { href: withToken(path), download: '' });
  document.body.append(a); a.click(); a.remove();
}
function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast('Copied'); } catch (e) { toast('Copy failed: select the text and copy it', 'error'); }
}

/* ------------------------------------------------------------------ audio capture -> WAV */
function bufToB64(buf) {
  const bytes = new Uint8Array(buf); let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
function encodeWav(samples, rate) {
  const n = samples.length, buf = new ArrayBuffer(44 + 2 * n), v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, 'RIFF'); v.setUint32(4, 36 + 2 * n, true); w(8, 'WAVE'); w(12, 'fmt ');
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, 2 * n, true);
  for (let i = 0; i < n; i++) { const x = Math.max(-1, Math.min(1, samples[i])); v.setInt16(44 + 2 * i, x < 0 ? x * 0x8000 : x * 0x7fff, true); }
  return buf;
}
let audioCtx = null;
async function decodeToMono(arrayBuffer) {
  audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
  const ab = await audioCtx.decodeAudioData(arrayBuffer.slice(0));
  const n = ab.length, out = new Float32Array(n);
  for (let c = 0; c < ab.numberOfChannels; c++) { const d = ab.getChannelData(c); for (let i = 0; i < n; i++) out[i] += d[i] / ab.numberOfChannels; }
  return { samples: out, rate: ab.sampleRate };
}
/* A "take" = {b64 (WAV), url (blob for playback), seconds}. */
async function takeFromFile(file) {
  const buf = await file.arrayBuffer();
  const head = new Uint8Array(buf.slice(0, 12));
  const isWav = String.fromCharCode(...head.slice(0, 4)) === 'RIFF' && String.fromCharCode(...head.slice(8, 12)) === 'WAVE';
  let wav = buf, seconds = null;
  if (!isWav) { const m = await decodeToMono(buf); wav = encodeWav(m.samples, m.rate); seconds = m.samples.length / m.rate; }
  return { b64: bufToB64(wav), url: URL.createObjectURL(new Blob([wav], { type: 'audio/wav' })), seconds, name: file.name };
}
function recorder(button, onTake, onError) {
  let rec = null, chunks = [], stream = null;
  button.addEventListener('click', async () => {
    if (rec && rec.state === 'recording') { rec.stop(); return; }
    if (!navigator.mediaDevices || !window.MediaRecorder) { onError(new Error('this browser cannot record audio (no MediaRecorder); upload a WAV instead')); return; }
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false } }); }
    catch (e) { onError(new Error('microphone access was refused: ' + e.message)); return; }
    chunks = []; rec = new MediaRecorder(stream);
    rec.ondataavailable = ev => { if (ev.data && ev.data.size) chunks.push(ev.data); };
    rec.onstop = async () => {
      stream.getTracks().forEach(t => t.stop());
      button.textContent = button.dataset.label || 'Record'; button.setAttribute('aria-pressed', 'false'); button.classList.remove('on');
      try {
        const blob = new Blob(chunks, { type: rec.mimeType || 'audio/webm' });
        const m = await decodeToMono(await blob.arrayBuffer());
        const wav = encodeWav(m.samples, m.rate);
        onTake({ b64: bufToB64(wav), url: URL.createObjectURL(new Blob([wav], { type: 'audio/wav' })), seconds: m.samples.length / m.rate, name: 'recording.wav' });
      } catch (e) { onError(new Error('could not convert the recording: ' + e.message)); }
    };
    rec.start();
    button.dataset.label = button.dataset.label || button.textContent;
    button.textContent = 'Stop'; button.setAttribute('aria-pressed', 'true'); button.classList.add('on');
  });
}

/* ------------------------------------------------------------------ tabs, theme */
function initTabs() {
  const tabs = $$('[role="tab"]');
  const show = (tab, focus) => {
    tabs.forEach(t => { const on = t === tab; t.setAttribute('aria-selected', on ? 'true' : 'false'); t.tabIndex = on ? 0 : -1; $('#' + t.getAttribute('aria-controls')).hidden = !on; });
    if (focus) tab.focus();
    try { localStorage.setItem('vf-tab', tab.id); } catch (e) { /* private mode */ }
    onPanel(tab.id.replace('tab-', ''));
  };
  tabs.forEach((t, i) => {
    t.addEventListener('click', () => show(t));
    t.addEventListener('keydown', ev => {
      const k = ev.key; let j = null;
      if (k === 'ArrowDown' || k === 'ArrowRight') j = (i + 1) % tabs.length;
      else if (k === 'ArrowUp' || k === 'ArrowLeft') j = (i - 1 + tabs.length) % tabs.length;
      else if (k === 'Home') j = 0; else if (k === 'End') j = tabs.length - 1;
      if (j !== null) { ev.preventDefault(); show(tabs[j], true); }
    });
  });
  let saved = null; try { saved = localStorage.getItem('vf-tab'); } catch (e) { saved = null; }
  const first = saved && $('#' + saved);
  show(first || tabs[0]);
  window.vfShowTab = id => show($('#tab-' + id));
}
function initTheme() {
  const modes = ['auto', 'light', 'dark'];
  let m = 'auto'; try { m = localStorage.getItem('vf-theme') || 'auto'; } catch (e) { m = 'auto'; }
  const apply = () => { if (m === 'auto') delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = m; $('#theme-btn').title = 'Theme: ' + m; redrawUnit(); };
  $('#theme-btn').addEventListener('click', () => { m = modes[(modes.indexOf(m) + 1) % 3]; try { localStorage.setItem('vf-theme', m); } catch (e) { /* ignore */ } apply(); toast('Theme: ' + m); });
  if (window.matchMedia) window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', redrawUnit);
  apply();
}
function onPanel(name) {
  if (name === 'units' && state.current && !$('#u-table tbody').children.length) searchUnits(0);
  if (name === 'lh' && !state.lhMeta) loadLhMeta();
}

/* ------------------------------------------------------------------ status, voices */
async function loadStatus() {
  const s = await GET('/api/status'); state.status = s;
  const host = clear($('#engine-status'));
  const badge = (on, text, title) => el('span', { class: 'badge ' + (on ? 'on' : 'off'), title }, el('span', { class: 'dot', 'aria-hidden': 'true' }), text + (on ? '' : ' (off)'));
  host.append(badge(s.engines.ms_engine, 'MS engine', 'original msttssyn.dll through sapi4render: exact'),
    badge(s.engines.lh_harness, 'L&H harness', 'original L&H voice DLLs through vfharness'),
    badge(true, 'Python', 'offline synthesis path (always available)'));
  $$('.engine-select').forEach(sel => {
    clear(sel);
    [['auto', 'auto (best available)'], ['engine', 'original engine (exact)'], ['hybrid', 'hybrid (engine front end)'], ['python', 'python (offline)']]
      .forEach(([v, t]) => sel.append(el('option', { value: v, disabled: (v === 'engine' || v === 'hybrid') && !s.engines.ms_engine ? true : null }, t)));
  });
}
async function refreshVoices(selectId) {
  const lib = await GET('/api/library');
  state.voices = lib.session;
  const want = selectId || (state.current && state.voices.some(v => v.id === state.current) ? state.current : (state.voices[0] || {}).id);
  state.current = want || null;
  renderLibrary(lib);
  const sel = $('#current-voice'); clear(sel);
  if (!state.voices.length) sel.append(el('option', { value: '' }, '(open a voice in the Library)'));
  state.voices.forEach(v => sel.append(el('option', { value: v.id }, v.name + (v.modified ? ' *' : '') + '  (' + v.origin + ')')));
  if (want) sel.value = want;
  await setCurrent(want || null);
  fillVoiceSelects(lib);
}
function fillVoiceSelects(lib) {
  $$('.voice-select').forEach(sel => {
    const keep = sel.value; clear(sel);
    const g1 = el('optgroup', { label: 'Stock voices' });
    (lib.stock || []).filter(s => !s.error).forEach(s => g1.append(el('option', { value: s.id }, s.name + ' (' + s.gender + ')')));
    sel.append(g1);
    if (state.voices.length) {
      const g2 = el('optgroup', { label: 'Session voices' });
      state.voices.forEach(v => g2.append(el('option', { value: v.id }, v.name)));
      sel.append(g2);
    }
    if (keep && $$('option', sel).some(o => o.value === keep)) sel.value = keep;
  });
}
/* The Units detail pane shows one unit of one voice (state.units.voice); switching voices empties it. */
function resetUnitPane() {
  unitData = null; state.units.voice = null;
  $('#u-title').textContent = 'Select a unit';
  ['#u-stats', '#u-audio', '#u-rout'].forEach(s => clear($(s)));
  msg('#u-rmsg', ''); msg('#u-msg', '');
  ['#u-wave', '#u-spec', '#u-lsf'].forEach(s => { const c = $(s); if (c) canvasCtx(c); });
  $('#u-replace').disabled = true;
}
async function setCurrent(id) {
  state.current = id || null;
  clear($('#u-table tbody'));
  if (state.units.voice !== state.current) { state.units.unit = null; if (state.units.voice || unitData) resetUnitPane(); }
  document.body.classList.toggle('no-voice', !id);
  if (!id) { state.detail = null; $('#current-hint').textContent = ''; return; }
  try {
    state.detail = await GET('/api/voices/' + id);
    const d = state.detail;
    const hint = $('#current-hint');
    hint.textContent = d.guid + (d.stock_guid ? '  stock' : '');
    hint.title = d.stock_guid ? 'This is a stock voice GUID: the first edit makes a copy with fresh GUIDs' : 'Mode GUID (Character.TTSModeID)';
    renderIdentity(); renderVariants(); renderBuild();
    if (!$('#panel-units').hidden) searchUnits(0);
  } catch (e) { toast(e.message, 'error'); }
}
async function reloadDetail() { if (state.current) { state.detail = await GET('/api/voices/' + state.current); renderIdentity(); renderVariants(); renderBuild(); } }

/* ------------------------------------------------------------------ Library */
function renderLibrary(lib) {
  const cards = clear($('#stock-cards'));
  (lib.stock || []).forEach(s => {
    if (s.error) { cards.append(el('div', { class: 'card off' }, el('h3', { text: s.id }), el('p', { class: 'hint', text: s.error }))); return; }
    cards.append(el('article', { class: 'card' },
      el('h3', { text: s.name }),
      el('p', { class: 'hint', text: s.speaker || '' }),
      el('p', {}, s.gender + ', ' + s.base_pitch_hz + ' Hz, ' + s.variants.length + ' variant' + (s.variants.length === 1 ? '' : 's')),
      el('div', { class: 'row' },
        el('button', { type: 'button', class: 'primary', onclick: ev => openSource(s.id, ev.target) }, 'Open'),
        el('button', { type: 'button', onclick: ev => quickSpeak(s.id, ev.target) }, 'Listen'))));
  });
  const sl = clear($('#session-list'));
  if (!lib.session.length) sl.append(el('p', { class: 'empty', text: 'Nothing open yet. Open a stock voice above.' }));
  lib.session.forEach(v => sl.append(el('div', { class: 'item' + (v.id === state.current ? ' sel' : '') },
    el('div', { class: 'grow' }, el('strong', { text: v.name }), el('span', { class: 'hint', text: '  ' + v.guid + '  ' + v.origin + (v.modified ? ', modified' : '') })),
    el('button', { type: 'button', onclick: () => { $('#current-voice').value = v.id; setCurrent(v.id).then(() => refreshVoices(v.id)); } }, v.id === state.current ? 'Current' : 'Select'),
    el('button', { type: 'button', onclick: ev => quickSpeak(v.id, ev.target) }, 'Listen'),
    el('button', { type: 'button', onclick: async () => { const name = prompt('Name of the copy', v.name + ' Copy'); if (name === null) return; try { const d = await POST('/api/voices/' + v.id + '/clone', { name }); await refreshVoices(d.id); toast('Copied as ' + d.name); } catch (e) { toast(e.message, 'error'); } } }, 'Clone'),
    el('button', { type: 'button', class: 'danger', 'aria-label': 'Close ' + v.name, onclick: async () => { if (v.modified && !confirm('Close ' + v.name + '? Unsaved changes are lost.')) return; await DEL('/api/voices/' + v.id); await refreshVoices(); } }, 'Close'))));
  const pl = clear($('#project-list'));
  if (!lib.projects.length) pl.append(el('p', { class: 'empty', text: 'No project folders found yet (Build & install > Save project).' }));
  lib.projects.forEach(p => pl.append(el('div', { class: 'item' },
    el('div', { class: 'grow' }, el('strong', { text: p.name || '?' }), el('span', { class: 'hint path', text: '  ' + p.path })),
    el('button', { type: 'button', onclick: ev => openSource(p.path, ev.target) }, 'Open'))));
  const chips = clear($('#lh-chips'));
  (lib.lh || []).forEach(v => chips.append(el('button', { type: 'button', class: 'chip', onclick: () => { vfShowTab('lh'); openLh(v.id); } }, v.language + ' ' + v.gender)));
  if (!(lib.lh || []).length) chips.append(el('p', { class: 'empty', text: 'Not found (unpack the pack first).' }));
}
async function openSource(src, btn) {
  await guarded(btn, '#open-msg', async () => {
    const d = await POST('/api/voices/open', { source: src });
    await refreshVoices(d.id);
    msg('#open-msg', 'Opened ' + d.name + ' ' + d.guid, 'ok');
    toast('Opened ' + d.name);
  });
}
async function quickSpeak(voice, btn) {
  const host = $('#quick-out');
  await guarded(btn, host, async () => {
    const text = $('#quick-text').value.trim() || 'Hello there.';
    const r = await runTask(POST('/api/speak', { voice, text, engine: $('#quick-engine').value }), host, 'speaking');
    clear(host); host.append(player(r.audio, (r.engine || '') + ' path, ' + fmt(r.seconds) + ' s'));
    const a = $('audio', host); if (a) a.play().catch(() => {});
    (r.notes || []).forEach(n => host.append(el('p', { class: 'hint', text: n })));
  });
}
function initLibrary() {
  $('#quick-speak').addEventListener('click', ev => { if (!state.current) { msg('#quick-out', 'Open a voice first.', 'error'); return; } quickSpeak(state.current, ev.target); });
  $('#open-path-btn').addEventListener('click', ev => { const p = $('#open-path').value.trim(); if (!p) { msg('#open-msg', 'Type a path first.', 'error'); return; } openSource(p, ev.target); });
  $('#open-path').addEventListener('keydown', ev => { if (ev.key === 'Enter') $('#open-path-btn').click(); });
  $('#upload-btn').addEventListener('click', ev => guarded(ev.target, '#open-msg', async () => {
    const f = $('#upload-vce').files[0]; if (!f) throw new Error('choose a .vce file');
    const c = $('#upload-cfg').files[0];
    const body = { name: f.name, vce: bufToB64(await f.arrayBuffer()) };
    if (c) body.cfg = bufToB64(await c.arrayBuffer());
    const d = await POST('/api/voices/upload', body);
    await refreshVoices(d.id); msg('#open-msg', 'Opened ' + d.name, 'ok');
  }));
  $('#installed-btn').addEventListener('click', ev => guarded(ev.target, '#installed-list', async () => {
    const host = clear($('#installed-list')); host.append(el('p', { class: 'hint', text: 'Asking the engines...' }));
    const r = await GET('/api/library/installed?refresh=1');
    clear(host);
    r.errors.forEach(e => host.append(el('p', { class: 'msg error', text: e })));
    if (r.modes.length) {
      const t = el('table', { class: 'data compact' }, el('caption', { class: 'sr', text: 'Installed voices' }),
        el('thead', {}, el('tr', {}, el('th', { scope: 'col', text: 'Mode' }), el('th', { scope: 'col', text: 'GUID' }), el('th', { scope: 'col', text: 'Engine' }))));
      const tb = el('tbody'); r.modes.forEach(m => tb.append(el('tr', {}, el('td', { text: m.name }), el('td', { class: 'mono', text: m.guid }), el('td', { text: m.engine }))));
      t.append(tb); host.append(t);
    }
    host.append(el('h4', { text: 'Custom voices installed: ' + (r.custom.length || 'none') }));
    r.custom.forEach(c => host.append(el('p', {}, c.id + ' (' + c.kind + ', ' + c.status + ')')));
  }));
}

/* ------------------------------------------------------------------ Designer */
function sliderRow(def, prefix, onInput) {
  const id = prefix + def.key;
  const input = el('input', { id, type: 'range', min: def.min, max: def.max, step: def.step, value: def.default, 'aria-describedby': id + '-help' });
  const out = el('output', { for: id, id: id + '-out' });
  const reset = el('button', { type: 'button', class: 'mini', 'aria-label': 'Reset ' + def.label, title: 'Reset', text: '↺' });
  const row = el('div', { class: 'slider' },
    el('label', { for: id }, def.label, def.unit ? el('span', { class: 'unit', text: ' (' + def.unit + ')' }) : null),
    el('div', { class: 'slider-line' }, input, out, reset),
    el('p', { class: 'hint', id: id + '-help', text: def.help || '' }));
  const upd = () => {
    const v = parseFloat(input.value);
    out.textContent = (def.step < 0.1 ? v.toFixed(2) : v.toFixed(1)) + (def.unit && def.unit !== 'x' ? ' ' + def.unit : (def.unit === 'x' ? 'x' : ''));
    const outside = def.rec_min !== undefined && (v < def.rec_min || v > def.rec_max);
    row.classList.toggle('warn', outside);
    row.classList.toggle('changed', Math.abs(v - def.default) > 1e-9);
    input.setAttribute('aria-valuetext', out.textContent + (outside ? ' (outside the recommended range)' : ''));
    if (onInput) onInput();
  };
  input.addEventListener('input', upd);
  reset.addEventListener('click', () => { input.value = def.default; upd(); });
  upd();
  return row;
}
function initDesigner() {
  const s = state.schema;
  const host = clear($('#d-sliders'));
  s.sliders.forEach(def => host.append(sliderRow(def, 'd-', null)));
  const ch = clear($('#d-classes'));
  s.duration_classes.forEach(c => ch.append(sliderRow({ key: 'cls-' + c, label: c, unit: 'x', min: 0.5, max: 2, step: 0.01, default: 1, rec_min: 0.6, rec_max: 1.6, help: '' }, 'd-', null)));
  const age = $('#d-age'); s.ages.forEach(a => age.append(el('option', { value: a.value }, a.label + ' (' + a.value + ')')));
  const ps = $('#d-preset'); state.presets.forEach(p => ps.append(el('option', { value: p.name }, p.name + '  (base ' + p.base + ')')));
  ps.addEventListener('change', () => { const p = state.presets.find(x => x.name === ps.value); $('#d-preset-desc').textContent = p ? p.description + (p.mode !== 'voice' ? '  Listen to the variant "' + p.mode + '".' : '') : ''; });
  $('#d-preset-load').addEventListener('click', () => {
    const p = state.presets.find(x => x.name === ps.value);
    if (!p) { resetDesign(); return; }
    setDesign(p.design);
    const base = $('#d-base'); if ($$('option', base).some(o => o.value === p.base)) base.value = p.base;
    if (p.mode !== 'voice') toast('This preset sounds right in its variant mode');
    msg('#d-msg', 'Loaded preset ' + p.name + ' (base voice ' + p.base + ').', 'ok');
  });
  $('#d-reset').addEventListener('click', () => { resetDesign(); msg('#d-msg', 'All parameters reset.', 'info'); });
  $('#d-save-json').addEventListener('click', () => {
    const blob = new Blob([JSON.stringify(collectDesign(), null, 1)], { type: 'application/json' });
    const a = el('a', { href: URL.createObjectURL(blob), download: ($('#d-name').value || 'design') + '.json' }); document.body.append(a); a.click(); a.remove();
  });
  $('#d-load-json').addEventListener('change', async ev => {
    const f = ev.target.files[0]; if (!f) return;
    try {
      const raw = JSON.parse(await f.text());
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) throw new Error(f.name + ' does not hold a design object');
      /* "presets NAME --json" wraps the design: {name, base, mode, description, design} */
      const wrapped = raw.design && typeof raw.design === 'object';
      setDesign(wrapped ? raw.design : raw);
      const notes = [];
      if (wrapped && typeof raw.base === 'string') {
        const base = $('#d-base');
        if ($$('option', base).some(o => o.value === raw.base)) { base.value = raw.base; notes.push('base voice ' + raw.base); }
      }
      if (wrapped && typeof raw.name === 'string' && state.presets.some(p => p.name === raw.name)) {
        $('#d-preset').value = raw.name; $('#d-preset').dispatchEvent(new Event('change')); notes.push('preset ' + raw.name);
      }
      msg('#d-msg', 'Loaded ' + f.name + (notes.length ? ' (' + notes.join(', ') + ')' : '') + '.', 'ok');
    } catch (e) { fail('#d-msg', e); }
    ev.target.value = '';
  });
  $('#d-run').addEventListener('click', ev => runDesign(ev.target));
}
const pairsToText = ps => (ps || []).map(p => p[0] + ':' + p[1]).join(', ');
function textToPairs(t, what) {
  const out = [];
  (t || '').split(/[,;\s]+/).filter(Boolean).forEach(part => {
    const m = part.split(/[:=]/); const a = parseFloat(m[0]), b = parseFloat(m[1]);
    if (m.length !== 2 || !isFinite(a) || !isFinite(b)) throw new Error('bad ' + what + ' point "' + part + '" (use X:Y)');
    out.push([a, b]);
  });
  return out;
}
function setRange(id, v) { const i = $('#' + id); if (!i) return; i.value = v; i.dispatchEvent(new Event('input')); }
function resetDesign() { setDesign(state.schema.defaults); $('#d-preset').value = ''; $('#d-preset-desc').textContent = ''; }
function setDesign(d) {
  const D = Object.assign({}, state.schema.defaults, d || {});
  state.schema.sliders.forEach(s => setRange('d-' + s.key, D[s.key] === null || D[s.key] === undefined ? s.default : D[s.key]));
  state.schema.duration_classes.forEach(c => setRange('d-cls-' + c, (D.duration_scale_by_class || {})[c] || 1));
  $('#d-name').value = D.name || ''; $('#d-gender').value = D.gender || ''; $('#d-age').value = D.age === null || D.age === undefined ? '' : String(D.age);
  $('#d-style').value = D.style || ''; $('#d-speaker').value = D.speaker || '';
  $('#d-base_pitch_hz').value = D.base_pitch_hz === null || D.base_pitch_hz === undefined ? '' : D.base_pitch_hz;
  $('#d-period_scale').value = D.period_scale === null || D.period_scale === undefined ? '' : D.period_scale;
  $('#d-formant_method').value = D.formant_method || 'envelope';
  $('#d-formant_warp').value = pairsToText(D.formant_warp); $('#d-excitation_eq').value = pairsToText(D.excitation_eq);
  $('#d-seed').value = D.seed === undefined ? 1 : D.seed;
  $('#d-level_compensation').checked = D.level_compensation !== false; $('#d-keep_variants').checked = D.keep_variants !== false;
  $('#d-variants').value = (D.variants || []).map(v => (v.name || '{name} Variant') + ' = ' + (v.effects || []).filter(e => typeof e === 'string').join(', ')).join('\n');
  state.extraVariantFields = (D.variants || []).map(v => { const c = Object.assign({}, v); delete c.name; delete c.effects; return c; });
}
function collectDesign() {
  const d = {};
  state.schema.sliders.forEach(s => { d[s.key] = parseFloat($('#d-' + s.key).value); });
  const cls = {};
  state.schema.duration_classes.forEach(c => { const v = parseFloat($('#d-cls-' + c).value); if (Math.abs(v - 1) > 1e-9) cls[c] = v; });
  d.duration_scale_by_class = cls;
  const txt = (id) => $('#' + id).value.trim() || null;
  d.name = txt('d-name'); d.gender = txt('d-gender'); d.style = txt('d-style'); d.speaker = txt('d-speaker');
  d.age = $('#d-age').value === '' ? null : parseInt($('#d-age').value, 10);
  d.base_pitch_hz = $('#d-base_pitch_hz').value === '' ? null : parseFloat($('#d-base_pitch_hz').value);
  d.period_scale = $('#d-period_scale').value === '' ? null : parseFloat($('#d-period_scale').value);
  d.formant_method = $('#d-formant_method').value;
  d.formant_warp = textToPairs($('#d-formant_warp').value, 'formant warp');
  d.excitation_eq = textToPairs($('#d-excitation_eq').value, 'EQ');
  d.seed = parseInt($('#d-seed').value || '1', 10);
  d.level_compensation = $('#d-level_compensation').checked; d.keep_variants = $('#d-keep_variants').checked;
  const extra = state.extraVariantFields || [];
  d.variants = $('#d-variants').value.split('\n').map(l => l.trim()).filter(Boolean).map((line, i) => {
    const k = line.indexOf('='); if (k < 0) throw new Error('variant line "' + line + '" needs NAME = effect, effect');
    return Object.assign({}, extra[i] || {}, { name: line.slice(0, k).trim() || '{name} Variant', effects: line.slice(k + 1).split(',').map(x => x.trim()).filter(Boolean) });
  });
  return d;
}
async function runDesign(btn) {
  const out = $('#d-out');
  await guarded(btn, '#d-msg', async () => {
    msg('#d-msg', '');
    const design = collectDesign();
    const body = { base: $('#d-base').value || 'sam', design, text: $('#d-text').value, engine: $('#d-engine').value, ab: $('#d-ab').checked,
      preset: $('#d-preset').value || null };
    const r = await runTask(POST('/api/design', body), '#d-progress', 'designing');
    clear(out);
    const v = r.voice;
    out.append(el('h4', { text: v.name + '  ' + v.guid }));
    if (r.warnings && r.warnings.length) msg('#d-msg', 'Designed with warnings', 'warn', r.warnings); else msg('#d-msg', 'Designed ' + v.name + '.', 'ok');
    if (r.preview && r.base_preview) abPlayers(out, { aid: r.base_preview.audio, label: 'A: base (' + r.base_preview.engine + ')' }, { aid: r.preview.audio, label: 'B: ' + v.name + ' (' + r.preview.engine + ')' });
    else if (r.preview) out.append(player(r.preview.audio, v.name + ' (' + r.preview.engine + ')'));
    if (r.preview && r.preview.variant) out.append(el('p', { class: 'hint', text: 'B plays the variant mode "' + r.preview.variant + '" that gives this preset its sound.' }));
    const rep = r.report || {}; const facts = [];
    if (rep.pitch) facts.push(['Pitch', rep.pitch.old_hz + ' -> ' + rep.pitch.new_hz + ' Hz' + (rep.pitch.period_scale !== 1 ? ', stored periods x' + fmt(rep.pitch.period_scale) : '')]);
    if (rep.durations) facts.push(['Durations', 'x' + fmt(rep.durations.mean_scale) + (rep.durations.clamped ? ', ' + rep.durations.clamped + ' clamped at the stretch limit' : '')]);
    if (rep.formant_warp) facts.push(['Formants', (rep.formant_warp.method || '') + (rep.formant_warp.lsd_db !== undefined ? ', refit ' + fmt(rep.formant_warp.lsd_db) + ' dB' : '')]);
    if (rep.loudness) facts.push(['Loudness', JSON.stringify(rep.loudness).slice(0, 80)]);
    if (facts.length) out.append(statsList(facts));
    out.append(el('div', { class: 'row wrap' },
      el('button', { type: 'button', class: 'primary', onclick: async () => { await refreshVoices(v.id); toast(v.name + ' is now the current voice'); } }, 'Make current'),
      el('button', { type: 'button', onclick: () => download('/api/voices/' + v.id + '/download/zip') }, 'Download .vce + .cfg (zip)'),
      el('button', { type: 'button', onclick: async () => { await refreshVoices(v.id); vfShowTab('build'); } }, 'Build & install...')));
    await refreshVoices(state.current);
  });
}
function statsList(pairs) {
  const dl = el('dl', { class: 'stats' });
  pairs.forEach(([k, v]) => dl.append(el('dt', { text: k }), el('dd', { text: v })));
  return dl;
}

/* ------------------------------------------------------------------ Units */
async function searchUnits(offset) {
  if (!state.current) return;
  const q = $('#u-q').value.trim();
  state.units.q = q; state.units.offset = Math.max(0, offset || 0);
  try {
    const r = await GET('/api/voices/' + state.current + '/units?q=' + encodeURIComponent(q) + '&offset=' + state.units.offset + '&limit=' + state.units.limit);
    state.units.total = r.total;
    const tb = clear($('#u-table tbody'));
    r.units.forEach(u => {
      const tr = el('tr', { tabindex: '0', class: u.unit === state.units.unit ? 'sel' : '', 'aria-label': 'Unit ' + u.unit + ' ' + u.label },
        el('td', { text: u.unit }), el('td', { text: u.label }), el('td', { text: u.frames }), el('td', { text: fmt(u.ms, 0) }), el('td', { text: fmt(u.voiced_pct, 0) + '%' }));
      tr.addEventListener('click', () => selectUnit(u.unit, tr));
      tr.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); selectUnit(u.unit, tr); } });
      tb.append(tr);
    });
    const last = Math.min(r.total, state.units.offset + r.units.length);
    $('#u-page').textContent = r.total ? (state.units.offset + 1) + '-' + last + ' of ' + r.total : 'no match';
    $('#u-prev').disabled = state.units.offset <= 0; $('#u-next').disabled = last >= r.total;
    const chips = clear($('#u-phones'));
    r.phones.forEach(p => chips.append(el('button', { type: 'button', class: 'chip' + (p === q ? ' on' : ''), onclick: () => { $('#u-q').value = p; searchUnits(0); } }, p)));
    msg('#u-msg', '');
  } catch (e) { fail('#u-msg', e); }
}
let unitData = null;
async function selectUnit(uid, row) {
  $$('#u-table tr.sel').forEach(r => r.classList.remove('sel')); if (row) row.classList.add('sel');
  state.units.unit = uid;
  const vid = state.current;
  try {
    const u = await GET('/api/voices/' + vid + '/units/' + uid);
    if (vid !== state.current) return;                 // the current voice changed meanwhile
    unitData = u; state.units.voice = vid;
    $('#u-title').textContent = 'Unit ' + u.unit + '  ' + u.label;
    const s = u.senone;
    const f0 = u.track.f0_hz.filter(x => x > 0);
    const [f0lo, f0hi] = minMax(f0);
    clear($('#u-stats')).append(statsList([
      ['Frames', u.n_frames + ' (' + u.track.voiced.filter(Boolean).length + ' voiced)'], ['Length', fmt(1000 * u.n_samples / u.rate, 1) + ' ms'],
      ['Stored F0', f0.length ? fmt(f0lo, 0) + '-' + fmt(f0hi, 0) + ' Hz' : 'unvoiced'],
      ['Senone', s ? s.phone + '[' + s.index + ']: ' + fmt(s.dur_mean_ms, 1) + ' ms mean, amp ' + fmt(s.gain, 3) : 'AltUnits unit'],
    ]));
    clear($('#u-audio')).append(player(u.audio, 'Unit ' + u.unit + ' (stored prosody)', 'unit' + u.unit + '.wav'));
    redrawUnit();
    $('#u-replace').disabled = !state.take;
  } catch (e) { fail('#u-msg', e); }
}
/* [min, max] of a numeric array with a loop: spreading an array into Math.min overflows the call stack for long arrays
 * (a unit replaced by a take of several seconds has 100k+ samples). */
function minMax(a) {
  let lo = Infinity, hi = -Infinity;
  for (let i = 0; i < a.length; i++) { const x = a[i]; if (x < lo) lo = x; if (x > hi) hi = x; }
  return [lo, hi];
}
function canvasCtx(c) {
  const dpr = window.devicePixelRatio || 1, w = c.clientWidth || 600, h = c.clientHeight || c.height;
  c.width = Math.round(w * dpr); c.height = Math.round(h * dpr);
  const g = c.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, w, h);
  return { g, w, h };
}
function redrawUnit() {
  const u = unitData; if (!u) return;
  const fg = cssVar('--accent') || '#3b5bdb', grid = cssVar('--line') || '#ccc', ink = cssVar('--muted') || '#666';
  { // waveform
    const { g, w, h } = canvasCtx($('#u-wave'));
    const pcm = u.pcm, n = pcm.length; const [mn, mx] = minMax(pcm); const peak = n ? Math.max(1, Math.abs(mn), Math.abs(mx)) : 1;
    g.strokeStyle = grid; g.lineWidth = 1;
    u.track.frame_start.forEach(fs => { const x = (fs / n) * w; g.beginPath(); g.moveTo(x, 0); g.lineTo(x, h); g.stroke(); });
    g.strokeStyle = fg; g.beginPath();
    const step = Math.max(1, Math.floor(n / (w * 2)));
    for (let x = 0; x < w; x++) {
      const a = Math.floor(x / w * n), b = Math.min(n, Math.floor((x + 1) / w * n) + 1);
      let lo = 0, hi = 0; for (let i = a; i < b; i += step) { if (pcm[i] < lo) lo = pcm[i]; if (pcm[i] > hi) hi = pcm[i]; }
      g.moveTo(x + 0.5, h / 2 - (hi / peak) * (h / 2 - 2)); g.lineTo(x + 0.5, h / 2 - (lo / peak) * (h / 2 - 2));
    }
    g.stroke();
  }
  { // spectrogram
    const c = $('#u-spec'); const { g, w, h } = canvasCtx(c);
    const sp = u.spectrogram; const raw = atob(sp.data); const F = sp.frames, B = sp.bins;
    const img = g.createImageData(F, B);
    const dark = matchMedia('(prefers-color-scheme: dark)').matches && document.documentElement.dataset.theme !== 'light' || document.documentElement.dataset.theme === 'dark';
    for (let f = 0; f < F; f++) for (let b = 0; b < B; b++) {
      const v = raw.charCodeAt(f * B + b) / 255; const o = ((B - 1 - b) * F + f) * 4;
      const t = Math.pow(v, 1.4);
      if (dark) { img.data[o] = 20 + 230 * t; img.data[o + 1] = 24 + 180 * t * t; img.data[o + 2] = 40 + 120 * (1 - t) * t + 60 * t; }
      else { img.data[o] = 255 - 220 * t; img.data[o + 1] = 255 - 200 * t; img.data[o + 2] = 255 - 90 * t; }
      img.data[o + 3] = 255;
    }
    const off = document.createElement('canvas'); off.width = F; off.height = B; off.getContext('2d').putImageData(img, 0, 0);
    g.imageSmoothingEnabled = true; g.drawImage(off, 0, 0, w, h);
    g.fillStyle = ink; g.font = '11px system-ui, sans-serif';
    [2000, 4000, 6000, 8000, 10000].forEach(hz => { const y = h - hz / sp.max_hz * h; g.fillText((hz / 1000) + 'k', 3, y + 4); });
  }
  { // LSF tracks + F0
    const { g, w, h } = canvasCtx($('#u-lsf'));
    const L = u.track.lsf_hz, F0 = u.track.f0_hz, nf = L.length, top = 11025;
    g.strokeStyle = grid; g.lineWidth = 1; g.fillStyle = ink; g.font = '11px system-ui, sans-serif';
    [2000, 4000, 6000, 8000, 10000].forEach(hz => { const y = h - hz / top * h; g.beginPath(); g.moveTo(0, y); g.lineTo(w, y); g.stroke(); g.fillText((hz / 1000) + 'k', 3, y - 2); });
    if (nf) {
      const X = i => nf === 1 ? w / 2 : 8 + i * (w - 16) / (nf - 1);
      const order = L[0].length;
      for (let k = 0; k < order; k++) {
        g.strokeStyle = 'hsl(' + Math.round(220 - 200 * k / order) + ' 70% 50%)'; g.lineWidth = 1.5; g.beginPath();
        for (let i = 0; i < nf; i++) { const y = h - L[i][k] / top * h; if (i) g.lineTo(X(i), y); else g.moveTo(X(i), y); }
        g.stroke();
        if (nf === 1) { g.fillStyle = g.strokeStyle; g.fillRect(X(0) - 2, h - L[0][k] / top * h - 2, 4, 4); }
      }
      g.strokeStyle = ink; g.setLineDash([4, 3]); g.lineWidth = 1.5; g.beginPath(); let on = false;
      for (let i = 0; i < nf; i++) { if (F0[i] > 0) { const y = h - (F0[i] / 500) * h; if (on) g.lineTo(X(i), y); else g.moveTo(X(i), y); on = true; } else on = false; }
      g.stroke(); g.setLineDash([]); g.fillStyle = ink; g.fillText('F0 (dashed, 0-500 Hz scale)', w - 170, 12);
    }
  }
}
function setTake(take, host, label) {
  state.take = take;
  clear(host);
  if (!take) return;
  const a = el('audio', { controls: true, src: take.url });
  host.append(el('div', { class: 'player' }, el('span', { class: 'plabel', text: label || 'Your take' }), a));
  $('#u-take').textContent = take.name + (take.seconds ? ' (' + fmt(take.seconds) + ' s)' : '');
  $('#u-replace').disabled = !state.units.unit;
}
function initUnits() {
  $('#u-search').addEventListener('click', () => searchUnits(0));
  $('#u-q').addEventListener('keydown', ev => { if (ev.key === 'Enter') searchUnits(0); });
  $('#u-prev').addEventListener('click', () => searchUnits(state.units.offset - state.units.limit));
  $('#u-next').addEventListener('click', () => searchUnits(state.units.offset + state.units.limit));
  $('#u-text-btn').addEventListener('click', ev => guarded(ev.target, '#u-msg', async () => {
    if (!state.current) throw new Error('open a voice first');
    const r = await POST('/api/voices/' + state.current + '/text_units', { text: $('#u-text').value });
    const tb = clear($('#u-table tbody'));
    r.segments.filter(s => s.unit > 0).forEach(s => {
      const tr = el('tr', { tabindex: '0' }, el('td', { text: s.unit }), el('td', { text: s.label }), el('td', { text: s.phone }), el('td', { text: fmt(s.dur_ms, 0) }), el('td', { text: '' }));
      tr.addEventListener('click', () => selectUnit(s.unit, tr));
      tr.addEventListener('keydown', ev2 => { if (ev2.key === 'Enter') selectUnit(s.unit, tr); });
      tb.append(tr);
    });
    $('#u-page').textContent = r.segments.length + ' segments (' + r.engine + ' path)';
    msg('#u-msg', 'Units the voice uses for "' + r.text + '" (third column: phone).', 'info');
  }));
  recorder($('#u-rec'), take => setTake(take, $('#u-take-audio'), 'Your recording'), e => fail('#u-rmsg', e));
  $('#u-file').addEventListener('change', async ev => { const f = ev.target.files[0]; if (!f) return; try { setTake(await takeFromFile(f), $('#u-take-audio'), f.name); } catch (e) { fail('#u-rmsg', e); } ev.target.value = ''; });
  $('#u-replace').addEventListener('click', ev => guarded(ev.target, '#u-rmsg', async () => {
    msg('#u-rmsg', ''); clear($('#u-rout'));
    if (!state.take || !state.units.unit) throw new Error('select a unit and record or upload a take first');
    const uid = state.units.unit; const oldAudio = unitData && unitData.audio;
    const r = await runTask(POST('/api/voices/' + state.current + '/units/' + uid + '/replace', { wav: state.take.b64 }), '#u-progress', 'replacing unit ' + uid);
    const out = clear($('#u-rout'));
    const snr = (r.report.snr_db === null || r.report.snr_db === undefined) ? 'n/a' : fmt(r.report.snr_db, 1) + ' dB';
    msg('#u-rmsg', 'Unit ' + uid + ' (' + r.label + ') replaced: ' + r.report.frames + ' frames, resynthesis SNR ' + snr + '.', 'ok');
    if (oldAudio) abPlayers(out, { aid: oldAudio, label: 'A: before' }, { aid: r.audio, label: 'B: your unit' });
    await refreshVoices(state.current);
    await selectUnit(uid);
  }));
}

/* ------------------------------------------------------------------ Adapt */
const PROMPTS = [
  'My favourite place to relax is a quiet garden after the rain.',
  'Please bring seven small boxes of fresh bread to the kitchen.',
  'How much would it cost to visit three cities in one week?',
  'The clever robot whispered a joke, and everyone laughed out loud.',
];
function addPrompt(text) {
  const p = { text: text || '', take: null };
  state.prompts.push(p);
  const idx = state.prompts.length;
  const txt = el('input', { type: 'text', value: p.text, 'aria-label': 'Transcript ' + idx, class: 'grow' });
  txt.addEventListener('input', () => { p.text = txt.value; });
  const rec = el('button', { type: 'button', class: 'rec', 'aria-pressed': 'false' }, 'Record');
  const file = el('input', { type: 'file', accept: 'audio/*,.wav' });
  const fileLbl = el('label', { class: 'file-btn' }, 'Upload', file);
  const status = el('span', { class: 'hint', text: 'no take' });
  const audioHost = el('div', { class: 'take' });
  const del = el('button', { type: 'button', class: 'mini danger', 'aria-label': 'Remove prompt ' + idx, text: '×' });
  const row = el('div', { class: 'prompt' }, el('span', { class: 'num', text: idx + '.' }), txt, rec, fileLbl, status, del, audioHost);
  const setT = t => { p.take = t; status.textContent = t ? fmt(t.seconds || 0) + ' s' : 'no take'; clear(audioHost); if (t) audioHost.append(el('audio', { controls: true, src: t.url })); };
  recorder(rec, setT, e => fail('#a-msg', e));
  file.addEventListener('change', async () => { const f = file.files[0]; if (!f) return; try { setT(await takeFromFile(f)); } catch (e) { fail('#a-msg', e); } file.value = ''; });
  del.addEventListener('click', () => { state.prompts.splice(state.prompts.indexOf(p), 1); row.remove(); });
  $('#a-rows').append(row);
}
const f0of = d => (d ? (d.f0_median_hz !== undefined ? d.f0_median_hz : d.f0_median) : null);
function initAdapt() {
  PROMPTS.forEach(addPrompt);
  $('#a-add').addEventListener('click', () => addPrompt(''));
  const s = $('#a-strength'); s.addEventListener('input', () => { $('#a-strength-out').textContent = parseFloat(s.value).toFixed(2); });
  $('#a-run').addEventListener('click', ev => guarded(ev.target, '#a-msg', async () => {
    if (!state.current) throw new Error('open a voice first');
    if (!state.status.engines.ms_engine) throw new Error('adaptation needs the original engine (sapi4render) on this computer');
    const recs = state.prompts.filter(p => p.take && p.text.trim()).map((p, i) => ({ text: p.text.trim(), wav: p.take.b64, name: p.take.name || ('prompt ' + (i + 1)) }));
    if (!recs.length) throw new Error('record or upload at least one prompt (with its transcript)');
    msg('#a-msg', '');
    const r = await runTask(POST('/api/voices/' + state.current + '/adapt', { recordings: recs, strength: parseFloat(s.value), replace_units: $('#a-replace').checked, name: $('#a-name').value.trim() }), '#a-progress', 'adapting');
    const out = clear($('#a-out'));
    msg('#a-msg', 'Adapted voice ' + r.voice.name + ' ' + r.voice.guid + ' added to the session.', 'ok');
    const est = (r.report.global && typeof r.report.global === 'object' && !Array.isArray(r.report.global)) ? r.report.global : (r.report.design || {});
    const facts = Object.entries(est).filter(([, v]) => typeof v === 'number').slice(0, 10).map(([k, v]) => [k, fmt(v, 3)]);
    if (facts.length) { out.append(el('h4', { text: 'Estimated from your recordings' })); out.append(statsList(facts)); }
    const meas = r.report.measured || [];
    if (meas.length) {
      const t = el('table', { class: 'data compact' }, el('caption', { text: 'Before / after (per recording)' }),
        el('thead', {}, el('tr', {}, ...['Text', 'F0 you', 'F0 base', 'F0 adapted', 'Distance base', 'Distance adapted'].map(h => el('th', { scope: 'col', text: h })))));
      const tb = el('tbody');
      meas.forEach(m => tb.append(el('tr', {}, el('td', { text: m.text.slice(0, 48) }), el('td', { text: fmt(f0of(m.recording), 0) }), el('td', { text: fmt(f0of(m.base), 0) }),
        el('td', { text: fmt(f0of(m.adapted), 0) }), el('td', { text: fmt(m.cepstral_distance_base, 3) }), el('td', { text: fmt(m.cepstral_distance_adapted, 3) }))));
      t.append(tb); out.append(el('div', { class: 'table-wrap' }, t));
    }
    (r.previews || []).forEach(p => { if (p.audio) abPlayers(out, { aid: p.original, label: 'A: you' }, { aid: p.audio, label: 'B: adapted voice' }); });
    out.append(el('div', { class: 'row' }, el('button', { type: 'button', class: 'primary', onclick: () => refreshVoices(r.voice.id) }, 'Make it the current voice')));
    await refreshVoices(state.current);
  }));
}

/* ------------------------------------------------------------------ Variants */
function renderVariants() {
  const d = state.detail; const tb = clear($('#v-table tbody'));
  if (!d) return;
  $('#v-inherit').textContent = 'Variants without their own pitch or reference speed inherit ' + d.inherited.base_pitch_hz + ' Hz / ' + d.inherited.base_speed_wpm + ' wpm (the .cfg header); the voice itself has ' + d.base_pitch_hz + ' Hz / ' + d.base_speed_wpm + ' wpm.';
  if (!d.variants_detail.length) tb.append(el('tr', {}, el('td', { colspan: '6', class: 'empty', text: 'No variants yet.' })));
  d.variants_detail.forEach(v => tb.append(el('tr', {},
    el('td', { text: v.index }), el('td', { text: v.name }),
    el('td', { class: 'mono', text: v.hidden ? 'hidden, ' + (v.chr_tag || 'no tag') : v.guid + (v.chr_tag ? '  ' + v.chr_tag : '') }),
    el('td', { text: v.effects.map(e => e.length > 60 ? e.slice(0, 57) + '...' : e).join('; ') || '-' }),
    el('td', { text: (v.base_pitch_hz ? v.base_pitch_hz + ' Hz' : '') + (v.base_speed_wpm ? ' ' + v.base_speed_wpm + ' wpm' : '') || 'inherit' }),
    el('td', {},
      el('button', { type: 'button', class: 'mini', onclick: ev => previewVariant(v, ev.target) }, 'Listen'),
      el('button', { type: 'button', class: 'mini danger', 'aria-label': 'Remove ' + v.name, onclick: async ev => {
        if (!confirm('Remove the variant ' + v.name + '?')) return;
        await guarded(ev.target, '#v-msg', async () => { const r = await DEL('/api/voices/' + state.current + '/variants/' + v.index); (r.notes || []).forEach(n => toast(n)); await refreshVoices(state.current); msg('#v-msg', 'Removed ' + v.name, 'ok'); });
      } }, 'Remove')))));
}
async function previewVariant(v, btn) {
  const host = $('#v-out');
  await guarded(btn, '#v-msg', async () => {
    const r = await runTask(POST('/api/speak', { voice: state.current, variant: v.name, text: $('#quick-text').value || 'Hello there.', engine: 'auto' }), host, 'speaking');
    clear(host); host.append(player(r.audio, v.name + ' (' + r.engine + ')'));
    const a = $('audio', host); if (a) a.play().catch(() => {});
  });
}
function initVariants() {
  const e = state.effects;
  const chips = clear($('#v-chips'));
  e.named.forEach(n => {
    const b = el('button', { type: 'button', class: 'chip', 'aria-pressed': 'false', title: n.description }, n.name);
    b.addEventListener('click', () => { const on = b.getAttribute('aria-pressed') !== 'true'; b.setAttribute('aria-pressed', on ? 'true' : 'false'); b.classList.toggle('on', on); descEffects(); });
    b.addEventListener('focus', () => { $('#v-effects-desc').textContent = n.name + ': ' + n.description; });
    chips.append(b);
  });
  const rv = $('#v-reverb'); e.reverb_presets.forEach(p => rv.append(el('option', { value: 'reverb:' + p.preset }, p.preset + ': ' + p.description)));
  $('#v-add').addEventListener('click', ev => guarded(ev.target, '#v-msg', async () => {
    if (!state.current) throw new Error('open a voice first');
    const effects = $$('#v-chips .chip.on').map(b => b.textContent);
    if (rv.value) effects.push(rv.value);
    $('#v-param').value.split(',').map(x => x.trim()).filter(Boolean).forEach(x => effects.push(x));
    const body = { name: $('#v-name').value.trim(), effects, chr_tag: $('#v-tag').value.trim(), hidden: $('#v-hidden').checked };
    if ($('#v-pitch').value) body.pitch_scale = parseFloat($('#v-pitch').value);
    if ($('#v-speed').value) body.base_speed_wpm = parseInt($('#v-speed').value, 10);   /* reference speed, not tempo */
    const r = await POST('/api/voices/' + state.current + '/variants', body);
    (r.notes || []).forEach(n => toast(n));
    await refreshVoices(state.current);
    msg('#v-msg', 'Added the variant. Listen to it in the table.', 'ok', r.notes);
  }));
}
function descEffects() {
  const on = $$('#v-chips .chip.on').map(b => b.textContent);
  $('#v-effects-desc').textContent = on.length ? 'Selected: ' + on.map(n => n + ' (' + state.effects.named.find(x => x.name === n).description + ')').join('; ') : '';
}

/* ------------------------------------------------------------------ Identity */
function renderIdentity() {
  const d = state.detail; if (!d) return; const i = d.identity;
  $('#i-name').value = i.name || ''; $('#i-gender').value = i.gender || 'male'; $('#i-age').value = i.age;
  $('#i-age-preset').value = $$('#i-age-preset option').some(o => o.value === String(i.age)) ? String(i.age) : '';
  $('#i-speaker').value = i.speaker || ''; $('#i-style').value = i.style || '';
  $('#i-pitch').value = i.base_pitch_hz; $('#i-speed').value = i.base_speed_wpm; $('#i-guid').textContent = i.guid; $('#i-newguid').checked = false;
  $('#i-retime').checked = false;
}
function initIdentity() {
  const ap = $('#i-age-preset'); ap.append(el('option', { value: '' }, '(custom)'));
  state.schema.ages.forEach(a => ap.append(el('option', { value: String(a.value) }, a.label + ' (' + a.value + ')')));
  ap.addEventListener('change', () => { if (ap.value) $('#i-age').value = ap.value; });
  $('#i-copy-guid').addEventListener('click', () => copyText($('#i-guid').textContent));
  $('#i-save').addEventListener('click', ev => guarded(ev.target, '#i-msg', async () => {
    if (!state.current) throw new Error('open a voice first');
    if (!$('#i-name').value.trim()) throw new Error('the voice needs a name');
    const body = { name: $('#i-name').value.trim(), gender: $('#i-gender').value, age: $('#i-age').value, speaker: $('#i-speaker').value, style: $('#i-style').value,
      base_pitch_hz: $('#i-pitch').value, base_speed_wpm: $('#i-speed').value, new_guid: $('#i-newguid').checked,
      retime: $('#i-retime').checked };
    const r = await POST('/api/voices/' + state.current + '/identity', body);
    await refreshVoices(state.current);
    msg('#i-msg', 'Saved. ' + r.name + ' ' + r.guid, 'ok', r.notes);
  }));
}

/* ------------------------------------------------------------------ Build & install */
function renderBuild() {
  const d = state.detail; const host = clear($('#b-downloads')); if (!d) return;
  const btn = (label, what) => el('button', { type: 'button', onclick: () => guarded(null, '#b-pmsg', async () => {
    const v = await GET('/api/voices/' + d.id + '/validate'); if (!v.ok) throw new ApiError('fix the validation errors first', v.errors);
    download('/api/voices/' + d.id + '/download/' + what);
  }) }, label);
  host.append(btn('.vce', 'vce'));
  if (d.variants_detail.some(v => v.where === '.cfg')) host.append(btn('.cfg (variants)', 'cfg'));
  host.append(btn('.vce + .cfg (zip)', 'zip'), btn('Project folder (zip)', 'project'));
}
function initBuild() {
  $('#b-validate').addEventListener('click', ev => guarded(ev.target, '#b-valid', async () => {
    if (!state.current) throw new Error('open a voice first');
    const r = await GET('/api/voices/' + state.current + '/validate');
    const host = clear($('#b-valid'));
    host.append(el('p', { class: 'msg ' + (r.ok ? (r.warnings.length ? 'warn' : 'ok') : 'error'), text: (r.ok ? 'Valid' : 'INVALID') + ': ' + r.errors.length + ' error(s), ' + r.warnings.length + ' warning(s).' }));
    const ul = el('ul', { class: 'problems' }); r.errors.concat(r.warnings).forEach(m => ul.append(el('li', { class: m.startsWith('error') ? 'e' : 'w', text: m }))); host.append(ul);
  }));
  $('#b-project').addEventListener('click', ev => guarded(ev.target, '#b-pmsg', async () => {
    if (!state.current) throw new Error('open a voice first');
    msg('#b-pmsg', '');
    const body = { dir: $('#b-dir').value.trim() };
    let start;
    try { start = await POST('/api/voices/' + state.current + '/project', body); } catch (e) {
      if (e.status !== 409) throw e;
      if (!confirm(e.message.replace(/; choose another folder, or confirm to overwrite it$/, '') + '.\n\nOverwrite it with ' + (state.detail ? state.detail.name : 'this voice') + '?')) { msg('#b-pmsg', 'Not saved: choose another folder.', 'info'); return; }
      start = await POST('/api/voices/' + state.current + '/project', Object.assign({ overwrite: true }, body));
    }
    const r = await runTask(Promise.resolve(start), '#b-pmsg', 'saving');
    msg('#b-pmsg', 'Project saved: ' + r.path, 'ok');
  }));
  $('#b-install').addEventListener('click', ev => guarded(ev.target, '#b-imsg', async () => {
    if (!state.current) throw new Error('open a voice first');
    const r = await POST('/api/voices/' + state.current + '/install', { cfg: $('#b-cfg').checked });
    const out = clear($('#b-iout'));
    if (!r.ok) { msg('#b-imsg', 'The install plan has errors; no script was written.', 'error', r.errors); }
    else msg('#b-imsg', 'Install script written. Run it in an administrator PowerShell; restart MS Agent programs afterwards.', 'ok', r.warnings);
    out.append(el('pre', { class: 'plan', tabindex: '0', text: r.plan }));
    if (r.ok) {
      out.append(el('div', { class: 'row wrap' },
        el('a', { class: 'button primary', href: withToken('/api/files/' + r.script), download: '' }, 'Download install script'),
        el('a', { class: 'button', href: withToken('/api/files/' + r.uninstall_script), download: '' }, 'Download uninstall script')));
      out.append(el('p', { class: 'hint' }, 'Saved at ', el('code', { text: r.script_path }), '. Run: ', el('code', { text: 'powershell -ExecutionPolicy Bypass -File "' + r.script_path + '"' })));
    }
    out.append(el('h4', { text: 'Use it in MS Agent' }));
    out.append(el('div', { class: 'row' }, el('span', { text: 'Character.TTSModeID = ' }), el('code', { class: 'guid', text: '"' + r.guid + '"' }), el('button', { type: 'button', class: 'mini', onclick: () => copyText(r.guid) }, 'Copy')));
    (r.variant_modes || []).forEach(m => out.append(el('p', { class: 'hint' }, 'Variant ', el('strong', { text: m.name }), ': ', el('code', { text: m.guid }))));
    ['vbscript', 'jscript'].forEach(lang => {
      const pre = el('pre', { class: 'code', tabindex: '0', text: r.snippets[lang] });
      out.append(el('div', { class: 'snippet' }, el('div', { class: 'row' }, el('strong', { text: lang === 'vbscript' ? 'VBScript' : 'JScript' }), el('button', { type: 'button', class: 'mini', onclick: () => copyText(r.snippets[lang]) }, 'Copy')), pre));
    });
  }));
}

/* ------------------------------------------------------------------ L&H */
const LH_SLIDERS = [
  { key: 'formant_shift', label: 'Formant shift', unit: 'x', min: 0.7, max: 1.4, step: 0.01, default: 1, rec_min: 0.8, rec_max: 1.3, help: '>1 smaller / younger vocal tract, <1 bigger.' },
  { key: 'pitch_semitones', label: 'Pitch', unit: 'semitones', min: -12, max: 12, step: 1, default: 0, rec_min: -8, rec_max: 8, help: 'Shifts every speaker preset.' },
  { key: 'pitch_table', label: 'Pitch table', unit: 'x', min: 0.5, max: 2, step: 0.01, default: 1, rec_min: 0.7, rec_max: 1.5, help: 'Multiplies every F0 (shared by all presets and effects).' },
  { key: 'breathiness', label: 'Breathiness', unit: '', min: -1, max: 1, step: 0.05, default: 0, rec_min: -0.8, rec_max: 0.8, help: 'Aspiration in voiced frames.' },
  { key: 'gain_db', label: 'Gain', unit: 'dB', min: -12, max: 12, step: 0.5, default: 0, rec_min: -9, rec_max: 6, help: 'Excitation level of every frame.' },
  { key: 'volume_table', label: 'Volume table', unit: 'x', min: 0.5, max: 2, step: 0.05, default: 1, rec_min: 0.6, rec_max: 1.6, help: 'Scales the volume steps.' },
];
const VQ_EDIT = ['tilt', 'p4_scale', 'return_decay', 'oq_long_period', 'oq_short_period', 'shimmer', 'oq_jitter'];
async function loadLhMeta() {
  try {
    state.lhMeta = await GET('/api/lh/voices');
    const ls = clear($('#lh-lang'));
    state.lhMeta.voices.forEach(v => ls.append(el('option', { value: v.code }, v.language + ' (' + v.code + ')')));
    if (state.lhMeta.voices.some(v => v.code === 'eng')) ls.value = 'eng';
    const ef = clear($('#lh-effect')); ef.append(el('option', { value: '' }, '(none)'));
    state.lhMeta.effects.forEach((n, i) => ef.append(el('option', { value: n }, i + ': ' + n)));
    const sp = clear($('#lh-speaker')); for (let i = 1; i <= 9; i++) sp.append(el('option', { value: i }, 'preset ' + i));
    if (!state.lhMeta.voices.length) msg('#lh-msg', 'No L&H voices found: unpack the pack first (python -m voiceforge unpack).', 'error');
  } catch (e) { fail('#lh-msg', e); }
}
async function openLh(spec, btn) {
  if (!state.lhMeta) await loadLhMeta();
  if (spec) { const m = /^lh:(\w+):(\w+)$/.exec(spec); if (m) { $('#lh-lang').value = m[1]; $('#lh-gender').value = m[2]; } }
  await guarded(btn, '#lh-msg', async () => {
    const d = await POST('/api/lh/open', { voice: spec || ('lh:' + $('#lh-lang').value + ':' + $('#lh-gender').value) });
    state.lh = d; renderLh(); msg('#lh-msg', 'Opened ' + d.name + ' (' + d.language + ' ' + d.gender + ').', 'ok');
  });
}
function renderLh() {
  const d = state.lh; if (!d) return;
  $('#lh-editor').hidden = false;
  clear($('#lh-info')).append(statsList([['Voice', d.name + ' (' + d.language + ', ' + d.gender + ')'], ['File', d.file + ', ' + d.build + ' build, codec ' + d.codec],
    ['Segments', String(d.present_segments)], ['Typical F0', fmt(d.default_f0_hz, 0) + ' Hz'], ['CLSID', d.clsid || '-']]));
  const sh = clear($('#lh-sliders'));
  LH_SLIDERS.forEach(s => sh.append(sliderRow(Object.assign({}, s, { default: s.default }), 'lh-', null)));
  const des = d.design || {};
  LH_SLIDERS.forEach(s => { if (des[s.key] !== undefined) setRange('lh-' + s.key, des[s.key]); });
  $('#lh-formant-method').value = des.formant_method || 'auto';
  if (!$('#lh-phones').value) $('#lh-phones').value = d.default_phones;
  const tb = clear($('#lh-speakers tbody'));
  (d.speakers || []).forEach((sp, i) => tb.append(el('tr', {}, el('th', { scope: 'row', text: String(i + 1) }),
    el('td', {}, el('input', { type: 'number', min: -8, max: 3, step: 1, value: sp.rate, 'aria-label': 'Preset ' + (i + 1) + ' rate', class: 'lh-sp', dataset: { i: i + 1, f: 'rate', orig: sp.rate } })),
    el('td', {}, el('input', { type: 'number', min: -120, max: 96, step: 1, value: sp.pitch, 'aria-label': 'Preset ' + (i + 1) + ' pitch', class: 'lh-sp', dataset: { i: i + 1, f: 'pitch', orig: sp.pitch } })))));
  const vqBox = $('#lh-vq-box');
  vqBox.hidden = !d.voice_quality;
  /* always empty the table: a voice without a voice-quality table must not keep (and send) the inputs of
   * a previously opened English voice */
  const th = clear($('#lh-vq thead')); const vb = clear($('#lh-vq tbody'));
  if (d.voice_quality) {
    th.append(el('tr', {}, el('th', { scope: 'col', text: 'Preset' }), ...VQ_EDIT.map(f => el('th', { scope: 'col', text: f }))));
    d.voice_quality.forEach((q, i) => vb.append(el('tr', {}, el('th', { scope: 'row', text: String(i + 1) }),
      ...VQ_EDIT.map(f => el('td', {}, el('input', { type: 'number', step: '0.01', value: Number(q[f]).toFixed(3), 'aria-label': 'Preset ' + (i + 1) + ' ' + f, class: 'lh-vq', dataset: { i: i + 1, f, orig: Number(q[f]).toFixed(3) } }))))));
  }
}
function collectLh() {
  const d = {};
  LH_SLIDERS.forEach(s => { const v = parseFloat($('#lh-' + s.key).value); if (Math.abs(v - s.default) > 1e-9) d[s.key] = v; });
  if (d.formant_shift !== undefined) d.formant_method = $('#lh-formant-method').value;
  const sp = {};
  $$('#lh-speakers .lh-sp').forEach(i => { if (String(i.value) !== String(i.dataset.orig)) { const k = i.dataset.i; sp[k] = sp[k] || { index: +k }; sp[k][i.dataset.f] = parseInt(i.value, 10); } });
  if (Object.keys(sp).length) d.speakers = Object.values(sp);
  const vq = {};
  if (state.lh && state.lh.voice_quality) $$('#lh-vq .lh-vq').forEach(i => { if (Math.abs(parseFloat(i.value) - parseFloat(i.dataset.orig)) > 5e-4) { const k = i.dataset.i; vq[k] = vq[k] || { index: +k }; vq[k][i.dataset.f] = parseFloat(i.value); } });
  if (Object.keys(vq).length) d.voice_quality = Object.values(vq);
  return d;
}
async function pushLhDesign() { const r = await POST('/api/lh/' + state.lh.id + '/design', { design: collectLh() }); state.lh.design = r.design; return r; }
function initLh() {
  $('#lh-open').addEventListener('click', ev => openLh(null, ev.target));
  $('#lh-preview').addEventListener('click', ev => guarded(ev.target, '#lh-pmsg', async () => {
    if (!state.lh) throw new Error('open an L&H voice first');
    await pushLhDesign();
    const body = { mode: $('#lh-mode').value, phones: $('#lh-phones').value, text: $('#lh-text').value, speaker: +$('#lh-speaker').value,
      rate_step: +$('#lh-rate').value, pitch_step: +$('#lh-pitch').value, effect: $('#lh-effect').value || null, compare: true };
    const r = await runTask(POST('/api/lh/' + state.lh.id + '/preview', body), '#lh-progress', 'L&H preview');
    const out = clear($('#lh-out'));
    if (r.original) abPlayers(out, { aid: r.original, label: 'A: original' }, { aid: r.audio, label: 'B: edited (' + r.engine + ')' });
    else out.append(player(r.audio, 'edited (' + r.engine + ')'));
    msg('#lh-pmsg', (r.changes && r.changes.length ? 'Edits: ' + r.changes.join('; ') : 'Rendered.') , 'ok');
  }));
  $('#lh-build').addEventListener('click', ev => guarded(ev.target, '#lh-pmsg', async () => {
    if (!state.lh) throw new Error('open an L&H voice first');
    await pushLhDesign();
    const r = await runTask(POST('/api/lh/' + state.lh.id + '/build'), '#lh-progress', 'building the DLL');
    const out = clear($('#lh-out'));
    out.append(el('p', {}, 'Patched DLL: ', el('code', { text: r.path }), ' (' + Math.round(r.size / 1024) + ' KB). ', el('a', { class: 'button primary', href: withToken('/api/files/' + r.file), download: '' }, 'Download')));
    msg('#lh-pmsg', r.changes.length ? 'Built with: ' + r.changes.join('; ') : 'Built (no changes: identical decoded voice).', 'ok');
  }));
  $('#lh-install').addEventListener('click', ev => guarded(ev.target, '#lh-pmsg', async () => {
    if (!state.lh) throw new Error('open an L&H voice first');
    const r = await POST('/api/lh/' + state.lh.id + '/install');
    const out = clear($('#lh-out'));
    out.append(el('pre', { class: 'plan', tabindex: '0', text: r.plan }));
    if (r.ok) {
      out.append(el('div', { class: 'row wrap' }, el('a', { class: 'button primary', href: withToken('/api/files/' + r.script), download: '' }, 'Download install script'),
        el('a', { class: 'button', href: withToken('/api/files/' + r.uninstall_script), download: '' }, 'Download restore script')));
      msg('#lh-pmsg', 'Script written; run it as administrator. The original DLL is backed up first.', 'ok', r.warnings);
    } else msg('#lh-pmsg', 'The plan has errors.', 'error', r.errors);
  }));
  $('#lh-reset').addEventListener('click', ev => guarded(ev.target, '#lh-pmsg', async () => { if (!state.lh) return; await POST('/api/lh/' + state.lh.id + '/design', { design: {} }); state.lh = await GET('/api/lh/' + state.lh.id); renderLh(); msg('#lh-pmsg', 'Edits reset.', 'info'); }));
}

/* ------------------------------------------------------------------ boot */
async function boot() {
  initTabs(); initTheme();
  try {
    await loadStatus();
    const [presets, schema, effects] = await Promise.all([GET('/api/presets'), GET('/api/design/schema'), GET('/api/effects')]);
    state.presets = presets.presets; state.schema = schema; state.effects = effects;
    initLibrary(); initDesigner(); initUnits(); initAdapt(); initVariants(); initIdentity(); initBuild(); initLh();
    await refreshVoices();
    $('#current-voice').addEventListener('change', ev => { setCurrent(ev.target.value).then(() => refreshVoices(ev.target.value)); });
    if (!$('#panel-lh').hidden) loadLhMeta();
  } catch (e) {
    document.body.prepend(el('div', { class: 'fatal', role: 'alert' }, 'Studio could not start: ' + e.message));
  }
}
document.addEventListener('DOMContentLoaded', boot);
