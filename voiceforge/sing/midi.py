"""Standard MIDI File (SMF) reader and writer in pure Python (ARCHITECTURE.md section 13).

Reading (:func:`parse_midi`) turns a type 0, 1 or 2 file (or a RIFF ``RMID`` wrapper) into a
monophonic :class:`~voiceforge.sing.melody.Melody` for singing:

* the header ``MThd`` gives the format, the track count and the division: ticks per quarter note,
  or SMPTE frames x ticks per frame (then one beat is one second at 60 bpm);
* each ``MTrk`` holds delta-time (variable-length quantity) events: channel messages with running
  status, ``F0``/``F7`` sysex and ``FF`` meta events (tempo ``51``, time signature ``58``, key
  signature ``59``, track name ``03``, lyric ``05``, text ``01``, end of track ``2F``); unknown
  chunks are skipped as the SMF specification asks;
* note on with velocity 0 counts as note off; a note off closes the oldest open note of that key
  and channel; notes still open at the end of the track end there;
* the tempo map comes from every track for types 0 and 1 (the conductor track) and from the chosen
  track for type 2;
* one track and/or channel is chosen (default: the track with the most notes outside the drum
  channel 10), and chords are reduced to their top (or bottom) note;
* lyric meta events (``FF 05``, or ``FF 01`` text events as in .kar karaoke files) that fall on a
  note's start become that note's syllable label.

Writing (:func:`melody_to_midi`) produces a type 0 or type 1 file with the tempo map, time and key
signature, track name, optional lyric events and the notes. Errors raise
:class:`voiceforge.errors.FormatError` with the byte offset.
"""
from __future__ import annotations

import logging
import os
import struct
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from ..errors import FormatError
from .melody import Melody, Note, key_name, key_signature

log = logging.getLogger('voiceforge.sing.midi')

__all__ = ['parse_midi', 'midi_info', 'read_smf', 'melody_to_midi', 'write_midi', 'SMF', 'Track', 'Event',
           'DRUM_CHANNEL']

#: 0-based MIDI channel of General MIDI percussion (channel 10)
DRUM_CHANNEL = 9
_MAX_VLQ_BYTES = 4
_CHANNEL_LEN = {0x80: 2, 0x90: 2, 0xA0: 2, 0xB0: 2, 0xC0: 1, 0xD0: 1, 0xE0: 2}


@dataclass
class Event:
    """One track event at absolute ``tick``. ``kind``: 'note_on', 'note_off', 'channel' (other
    channel message), 'meta' or 'sysex'. Channel events carry ``channel`` and ``data`` (the data
    bytes); meta events carry ``meta`` (type byte) and ``data`` (payload)."""
    tick: int
    kind: str
    channel: int = -1
    status: int = 0
    meta: int = -1
    data: bytes = b''


@dataclass
class Track:
    """One ``MTrk`` chunk: its events in file order and its name (meta ``03``, may be empty)."""
    events: List[Event] = field(default_factory=list)
    name: str = ''
    end_tick: int = 0


@dataclass
class SMF:
    """A parsed Standard MIDI File: ``format`` (0/1/2), ``division`` (ticks per quarter, or for
    SMPTE ``ticks_per_second`` is set and ``division`` < 0) and the tracks."""
    format: int
    division: int
    tracks: List[Track]
    ticks_per_second: Optional[float] = None


# =============================================================================================
# low-level reading
# =============================================================================================
def _load(src: Union[bytes, bytearray, memoryview, str, 'os.PathLike[str]']) -> bytes:
    if isinstance(src, (bytes, bytearray, memoryview)):
        return bytes(src)
    with open(os.fspath(src), 'rb') as f:
        return f.read()


def _vlq(buf: bytes, pos: int, end: int) -> Tuple[int, int]:
    """Read a variable-length quantity (7 bits per byte, high bit = more, at most 4 bytes)."""
    v = 0
    for i in range(_MAX_VLQ_BYTES):
        if pos >= end:
            raise FormatError('MIDI: truncated variable-length number at byte %d' % pos)
        b = buf[pos]
        pos += 1
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            return v, pos
    raise FormatError('MIDI: variable-length number longer than 4 bytes at byte %d' % (pos - _MAX_VLQ_BYTES))


def _unwrap_rmid(data: bytes) -> bytes:
    """The SMF inside a RIFF ``RMID`` file (``data`` chunk), or ``data`` unchanged."""
    if data[:4] == b'RIFF' and data[8:12] == b'RMID':
        pos = 12
        while pos + 8 <= len(data):
            cid, size = data[pos:pos + 4], struct.unpack_from('<I', data, pos + 4)[0]
            if cid == b'data':
                return data[pos + 8:pos + 8 + size]
            pos += 8 + size + (size & 1)
        raise FormatError('RIFF RMID file without a data chunk')
    return data


def _read_track(buf: bytes, pos: int, end: int, index: int) -> Track:
    trk = Track()
    tick = 0
    running = 0
    while pos < end:
        delta, pos = _vlq(buf, pos, end)
        tick += delta
        if pos >= end:
            raise FormatError('MIDI track %d: truncated event at byte %d' % (index, pos))
        b = buf[pos]
        if b == 0xFF:                                        # meta event
            if pos + 2 > end:
                raise FormatError('MIDI track %d: truncated meta event at byte %d' % (index, pos))
            mtype = buf[pos + 1]
            n, p2 = _vlq(buf, pos + 2, end)
            if p2 + n > end:
                raise FormatError('MIDI track %d: meta event %02X at byte %d runs past the track end'
                                  % (index, mtype, pos))
            payload = buf[p2:p2 + n]
            pos = p2 + n
            trk.events.append(Event(tick, 'meta', meta=mtype, status=0xFF, data=payload))
            if mtype == 0x03 and not trk.name:
                trk.name = payload.decode('latin-1', 'replace').strip('\0 ').strip()
            if mtype == 0x2F:                                # end of track
                trk.end_tick = tick
                return trk
            running = 0                                      # meta/sysex cancel running status
            continue
        if b in (0xF0, 0xF7):                                # sysex / escape
            n, p2 = _vlq(buf, pos + 1, end)
            if p2 + n > end:
                raise FormatError('MIDI track %d: sysex at byte %d runs past the track end' % (index, pos))
            trk.events.append(Event(tick, 'sysex', status=b, data=buf[p2:p2 + n]))
            pos = p2 + n
            running = 0
            continue
        if b & 0x80:
            status = b
            pos += 1
            if status >= 0xF0:
                raise FormatError('MIDI track %d: system message %02X is not allowed in a file (byte %d)'
                                  % (index, status, pos - 1))
            running = status
        else:
            if not running:
                raise FormatError('MIDI track %d: data byte %02X without a status (byte %d)' % (index, b, pos))
            status = running
        n = _CHANNEL_LEN[status & 0xF0]
        if pos + n > end:
            raise FormatError('MIDI track %d: truncated channel message at byte %d' % (index, pos))
        d = buf[pos:pos + n]
        pos += n
        hi, ch = status & 0xF0, status & 0x0F
        if hi == 0x90 and d[1] > 0:
            kind = 'note_on'
        elif hi == 0x80 or hi == 0x90:
            kind = 'note_off'
        else:
            kind = 'channel'
        trk.events.append(Event(tick, kind, channel=ch, status=status, data=bytes(d)))
    log.debug('MIDI track %d has no end-of-track event', index)
    trk.end_tick = tick
    return trk


def read_smf(src: Union[bytes, str, 'os.PathLike[str]']) -> SMF:
    """Parse the chunks and events of a Standard MIDI File (bytes or a path)."""
    data = _unwrap_rmid(_load(src))
    if data[:4] != b'MThd' or len(data) < 14:
        raise FormatError('not a Standard MIDI File (no MThd header)')
    hlen = struct.unpack_from('>I', data, 4)[0]
    if hlen < 6:
        raise FormatError('MIDI header is %d bytes, expected 6' % hlen)
    fmt, ntrk, div = struct.unpack_from('>HHH', data, 8)
    if fmt not in (0, 1, 2):
        raise FormatError('unsupported MIDI file format %d (0, 1 or 2)' % fmt)
    tps = None
    if div & 0x8000:
        fps = 256 - (div >> 8)
        tpf = div & 0xFF
        if fps not in (24, 25, 29, 30) or tpf == 0:
            raise FormatError('bad SMPTE division %04X' % div)
        tps = (29.97 if fps == 29 else float(fps)) * tpf
        division = -1
    else:
        if div == 0:
            raise FormatError('MIDI division is 0 ticks per quarter note')
        division = div
    pos = 8 + hlen
    tracks: List[Track] = []
    while pos + 8 <= len(data) and len(tracks) < ntrk:
        cid = data[pos:pos + 4]
        size = struct.unpack_from('>I', data, pos + 4)[0]
        body = pos + 8
        end = body + size
        if end > len(data):
            if cid == b'MTrk':
                log.warning('MIDI track %d is truncated (%d of %d bytes)', len(tracks), len(data) - body, size)
                end = len(data)
            else:
                break
        if cid == b'MTrk':
            tracks.append(_read_track(data, body, end, len(tracks)))
        else:
            log.debug('skipping unknown MIDI chunk %r', cid)
        pos = end
    if len(tracks) < ntrk:
        log.warning('MIDI header announces %d tracks, found %d', ntrk, len(tracks))
    if not tracks:
        raise FormatError('MIDI file has no tracks')
    if fmt == 0 and len(tracks) > 1:
        log.warning('type 0 MIDI file with %d tracks; reading all', len(tracks))
    return SMF(fmt, division, tracks, tps)


# =============================================================================================
# notes, tempo map, lyrics
# =============================================================================================
@dataclass
class _RawNote:
    tick: int
    end: int
    key: int
    vel: int
    channel: int
    track: int


def _track_notes(trk: Track, index: int) -> List[_RawNote]:
    open_: Dict[Tuple[int, int], List[Tuple[int, int]]] = {}
    out: List[_RawNote] = []
    for e in trk.events:
        if e.kind == 'note_on':
            open_.setdefault((e.channel, e.data[0]), []).append((e.tick, e.data[1]))
        elif e.kind == 'note_off':
            q = open_.get((e.channel, e.data[0]))
            if q:
                st, vel = q.pop(0)
                out.append(_RawNote(st, e.tick, e.data[0], vel, e.channel, index))
    for (ch, k), q in open_.items():
        for st, vel in q:
            out.append(_RawNote(st, max(trk.end_tick, st + 1), k, vel, ch, index))
    out.sort(key=lambda n: (n.tick, -n.key))
    return out


def _tempo_events(smf: SMF, tracks: Sequence[int]) -> List[Tuple[int, float]]:
    """[(tick, bpm)] sorted, from the given tracks' FF 51 events."""
    out: Dict[int, float] = {}
    for i in tracks:
        for e in smf.tracks[i].events:
            if e.kind == 'meta' and e.meta == 0x51 and len(e.data) == 3:
                us = (e.data[0] << 16) | (e.data[1] << 8) | e.data[2]
                if us > 0:
                    out[e.tick] = 60e6 / us
    return sorted(out.items())


def _first_meta(smf: SMF, tracks: Sequence[int], meta: int) -> Optional[bytes]:
    best: Optional[Tuple[int, bytes]] = None
    for i in tracks:
        for e in smf.tracks[i].events:
            if e.kind == 'meta' and e.meta == meta and (best is None or e.tick < best[0]):
                best = (e.tick, e.data)
    return best[1] if best else None


def _lyrics(trk: Track) -> Dict[int, str]:
    """{tick: text} of lyric events (FF 05); .kar-style text events (FF 01) when there are none."""
    def collect(meta: int) -> Dict[int, str]:
        d: Dict[int, str] = {}
        for e in trk.events:
            if e.kind == 'meta' and e.meta == meta:
                s = e.data.decode('latin-1', 'replace')
                if meta == 0x01 and s.startswith('@'):
                    continue                                     # .kar header lines
                s = s.lstrip('/\\').replace('\r', ' ').replace('\n', ' ').strip()
                if s:
                    d[e.tick] = (d[e.tick] + ' ' + s) if e.tick in d else s
        return d
    return collect(0x05) or collect(0x01)


def _info_for(smf: SMF) -> List[dict]:
    rows = []
    for i, t in enumerate(smf.tracks):
        notes = _track_notes(t, i)
        chans = sorted({n.channel for n in notes})
        melodic = [n for n in notes if n.channel != DRUM_CHANNEL]
        rows.append({'index': i, 'name': t.name, 'n_notes': len(notes), 'n_melodic': len(melodic), 'channels': chans,
                     'lowest': min((n.key for n in melodic), default=None),
                     'highest': max((n.key for n in melodic), default=None),
                     'has_lyrics': bool(_lyrics(t))})
    return rows


def midi_info(src: Union[bytes, str, 'os.PathLike[str]']) -> dict:
    """Summary of a MIDI file for choosing a track: ``format``, ``division``, ``tracks`` (index,
    name, n_notes, n_melodic, channels (0-based), lowest/highest pitch, has_lyrics), ``tempo``
    (first bpm), ``time_signature`` and ``key``."""
    smf = read_smf(src)
    allt = list(range(len(smf.tracks)))
    tm = _tempo_events(smf, allt)
    ts = _first_meta(smf, allt, 0x58)
    ks = _first_meta(smf, allt, 0x59)
    return {'format': smf.format, 'division': smf.division, 'smpte_ticks_per_second': smf.ticks_per_second,
            'tracks': _info_for(smf), 'tempo': tm[0][1] if tm else 120.0,
            'time_signature': (ts[0], 1 << ts[1]) if ts and len(ts) >= 2 else (4, 4),
            'key': _key_from_meta(ks) if ks else None}


def _key_from_meta(data: bytes) -> Optional[str]:
    if len(data) < 2:
        return None
    sf = data[0] - 256 if data[0] > 127 else data[0]
    minor = data[1] == 1
    if not -7 <= sf <= 7:
        return None
    major_tonic = (sf * 7) % 12
    return key_name((major_tonic - 3) % 12, 'minor') if minor else key_name(major_tonic, 'major')


def parse_midi(src: Union[bytes, str, 'os.PathLike[str]'], track: Optional[int] = None, channel: Optional[int] = None,
               mono: str = 'top', include_drums: bool = False, lyrics: bool = True, title: Optional[str] = None) -> Melody:
    """A monophonic :class:`Melody` from a MIDI file (bytes or path).

    * ``track``: 0-based track index; None picks the track with the most melodic notes;
    * ``channel``: 0-based channel (0..15) to keep; None keeps all channels of the track;
    * ``mono``: 'top' keeps the highest note of a chord, 'bottom' the lowest, 'all' keeps every note
      (the melody may then be polyphonic; the renderer reduces it to 'top');
    * ``include_drums``: also read channel 10 (percussion, normally skipped);
    * ``lyrics``: attach lyric events to the notes they start with.

    Raises :class:`voiceforge.errors.FormatError` for a damaged file, a bad selection or a file
    without notes."""
    if mono not in ('top', 'bottom', 'all'):
        raise ValueError("mono must be 'top', 'bottom' or 'all'")
    if channel is not None and not 0 <= int(channel) <= 15:
        raise ValueError('channel must be 0..15 (MIDI channel 1..16 minus one)')
    smf = read_smf(src)
    per_track = [_track_notes(t, i) for i, t in enumerate(smf.tracks)]

    def usable(notes: List[_RawNote]) -> List[_RawNote]:
        return [n for n in notes if (channel is None or n.channel == channel)
                and (include_drums or channel == DRUM_CHANNEL or n.channel != DRUM_CHANNEL)]
    if track is None:
        counts = [len(usable(ns)) for ns in per_track]
        if not any(counts):
            raise FormatError('the MIDI file has no %snotes%s' % ('' if include_drums else 'melodic ',
                                                                  '' if channel is None else ' on channel %d' % channel))
        track = max(range(len(counts)), key=lambda i: (counts[i], -i))
    if not 0 <= int(track) < len(smf.tracks):
        raise FormatError('track %d does not exist (the file has %d)' % (track, len(smf.tracks)))
    track = int(track)
    notes = usable(per_track[track])
    if not notes:
        raise FormatError('track %d has no usable notes' % track)
    tempo_tracks = [track] if smf.format == 2 else list(range(len(smf.tracks)))
    ticks_tempo = _tempo_events(smf, tempo_tracks)
    if smf.ticks_per_second:
        tpb = smf.ticks_per_second            # SMPTE: one beat = one second at 60 bpm
        tempo_map: List[Tuple[float, float]] = []
        tempo = 60.0
    else:
        tpb = float(smf.division)
        tempo_map = [(t / tpb, bpm) for t, bpm in ticks_tempo]
        tempo = tempo_map[0][1] if tempo_map and tempo_map[0][0] == 0 else 120.0
        if tempo_map and tempo_map[0][0] != 0:
            tempo_map.insert(0, (0.0, 120.0))
        if len(tempo_map) == 1:
            tempo_map = []
    lyr = _lyrics(smf.tracks[track]) if lyrics else {}
    out: List[Note] = []
    for n in notes:
        out.append(Note(n.key, n.tick / tpb, max(n.end - n.tick, 1) / tpb, velocity=max(1, min(127, n.vel)),
                        syllable=lyr.get(n.tick)))
    ts = _first_meta(smf, tempo_tracks, 0x58)
    ks = _first_meta(smf, tempo_tracks + [track], 0x59)
    name = smf.tracks[track].name or (smf.tracks[0].name if smf.format == 1 else '')
    mel = Melody(notes=out, tempo=tempo, key=(_key_from_meta(ks) if ks else None) or 'C',
                 time_signature=(ts[0], 1 << ts[1]) if ts and len(ts) >= 2 else (4, 4),
                 title=title if title is not None else name, tempo_map=tempo_map,
                 source='MIDI track %d%s' % (track, '' if channel is None else ' channel %d' % channel))
    if mono != 'all':
        syl = {round(n.start, 9): n.syllable for n in mel.notes if n.syllable}
        mel = mel.monophonic(mono)
        for n in mel.notes:
            if not n.syllable:
                n.syllable = syl.get(round(n.start, 9))
    log.info('MIDI: %s', mel)
    return mel


# =============================================================================================
# writing
# =============================================================================================
def _vlq_bytes(v: int) -> bytes:
    if v < 0:
        raise ValueError('negative delta time')
    out = [v & 0x7F]
    v >>= 7
    while v:
        out.append(0x80 | (v & 0x7F))
        v >>= 7
    return bytes(reversed(out))


def _meta(tick: int, mtype: int, payload: bytes) -> Tuple[int, int, bytes]:
    return (tick, 0, b'\xFF' + bytes([mtype]) + _vlq_bytes(len(payload)) + payload)


def _chunk(events: List[Tuple[int, int, bytes]], running_status: bool) -> bytes:
    events = sorted(events, key=lambda e: (e[0], e[1]))
    body = bytearray()
    last = 0
    run = 0
    for tick, _, raw in events:
        body += _vlq_bytes(tick - last)
        last = tick
        st = raw[0]
        if running_status and 0x80 <= st < 0xF0 and st == run:
            body += raw[1:]
        else:
            body += raw
            run = st if 0x80 <= st < 0xF0 else 0
    body += _vlq_bytes(0) + b'\xFF\x2F\x00'
    return b'MTrk' + struct.pack('>I', len(body)) + bytes(body)


def melody_to_midi(melody: Melody, ppq: int = 480, fmt: int = 1, channel: int = 0, program: Optional[int] = 52,
                   lyrics: bool = True, running_status: bool = True) -> bytes:
    """A Standard MIDI File of ``melody``: type ``fmt`` (0 = one track; 1 = conductor track with
    tempo/time/key, then the notes), ``ppq`` ticks per quarter note, notes on ``channel`` (0-based)
    with General MIDI ``program`` (52 = choir aahs; None = no program change), lyric events for
    the syllables when ``lyrics``."""
    if fmt not in (0, 1):
        raise ValueError('fmt must be 0 or 1')
    if not 0 <= channel <= 15:
        raise ValueError('channel must be 0..15')
    probs = melody.validate()
    if probs:
        raise FormatError('cannot write an invalid melody: %s' % '; '.join(probs[:3]))
    conductor: List[Tuple[int, int, bytes]] = []
    tm = melody._tempo_segments()
    for b, bpm in tm:
        us = max(1, min(0xFFFFFF, int(round(60e6 / bpm))))
        conductor.append(_meta(int(round(b * ppq)), 0x51, us.to_bytes(3, 'big')))
    num, den = melody.time_signature
    dd = max(0, int(den).bit_length() - 1)
    conductor.append(_meta(0, 0x58, bytes([num & 0xFF, dd, 24, 8])))
    try:
        sf, mi = key_signature(melody.key)
        conductor.append(_meta(0, 0x59, bytes([sf & 0xFF, mi])))
    except FormatError:
        pass
    notes_ev: List[Tuple[int, int, bytes]] = []
    if melody.title:
        notes_ev.append(_meta(0, 0x03, melody.title.encode('latin-1', 'replace')))
    if program is not None:
        notes_ev.append((0, 1, bytes([0xC0 | channel, int(program) & 0x7F])))
    for n in melody.notes:
        if n.pitch is None:
            continue
        on = int(round(n.start * ppq))
        off = max(on + 1, int(round(n.end * ppq)))
        if lyrics and n.syllable:
            notes_ev.append(_meta(on, 0x05, n.syllable.encode('latin-1', 'replace')))
        notes_ev.append((on, 3, bytes([0x90 | channel, n.pitch, max(1, min(127, int(n.velocity)))])))
        notes_ev.append((off, 2, bytes([0x80 | channel, n.pitch, 0x40])))   # offs sort before ons at a tick
    head = b'MThd' + struct.pack('>IHHH', 6, fmt, 1 if fmt == 0 else 2, ppq)
    if fmt == 0:
        return head + _chunk(conductor + notes_ev, running_status)
    return head + _chunk(conductor, running_status) + _chunk(notes_ev, running_status)


def write_midi(melody: Melody, path: Union[str, 'os.PathLike[str]'], **kw: Any) -> str:
    """Write :func:`melody_to_midi` output to ``path``; returns the path."""
    data = melody_to_midi(melody, **kw)
    p = os.fspath(path)
    with open(p, 'wb') as f:
        f.write(data)
    return p
