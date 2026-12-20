"""The messages between the FL Studio plugin and the singer (``python -m voiceforge.singer serve``).

They go over the singer's standard input (plugin to singer) and standard output (singer to plugin). Each
message is one frame::

    u32 header length | u32 payload length | header (UTF-8 JSON object) | payload (bytes)

(little-endian). The header's ``type`` says what it is. Only ``edit`` has a payload: float32 mono samples.

Plugin to singer:

* ``hello`` ``{v, rate, settings, state}``: first. ``state`` is what the plugin saved in the project (the
  learned notes). The singer answers ``ready``.
* ``settings`` ``{settings}``: voice, lyrics, singing parameters, lookahead... (any of them).
* ``block`` ``{t, n, playing, ppq, tempo, offline, events}``: every audio block: its first sample ``t``
  (counted from the plugin's start), length ``n``, FL Studio playing or not, the song position ``ppq`` (quarter
  notes) and ``tempo`` (bpm) at ``t``, ``offline`` while FL Studio exports, and the note events of the block
  (``[kind, offset, pitch, velocity]``, kind ``"on"`` or ``"off"``). During an export the plugin waits for the
  ``ack`` of each block before it plays it.
* ``forget``: forget the learned notes. ``get_state``: the singer answers ``state``. ``voices``: answers
  ``voices``. ``bye``: the singer stops.

Singer to plugin:

* ``ready`` ``{v, latency, status}``: ``latency`` is the lookahead to report to FL Studio (seconds).
* ``edit`` ``{t0, fade, n, how}`` + ``n`` float32 samples: from sample ``t0`` on, what the plugin plays is the
  payload, then silence; the first ``fade`` samples cross-fade from what was there (raised cosine).
* ``ack`` ``{t}``: every edit for the block at ``t`` was sent (export).
* ``status`` ``{voice, notes, phrases, ready, syllables, late, problems, latency, ...}``: for the plugin's
  window; when ``latency`` changes the plugin reports the new one to FL Studio (while stopped).
* ``state`` ``{state}``, ``voices`` ``{voices}``, ``error`` ``{text}``.
"""
from __future__ import annotations

import json
import struct
from typing import Any, BinaryIO, Optional, Tuple

import numpy as np

__all__ = ['VERSION', 'ProtocolError', 'encode', 'read_message', 'write_message', 'edit_message', 'edit_from']

#: protocol version (``hello`` and ``ready`` carry it)
VERSION = 1
_FRAME = struct.Struct('<II')
MAX_HEADER = 1 << 20
MAX_PAYLOAD = 1 << 28


class ProtocolError(Exception):
    """A frame that cannot be read."""


def encode(header: dict, payload: bytes = b'') -> bytes:
    """One frame."""
    h = json.dumps(header, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')
    return _FRAME.pack(len(h), len(payload)) + h + payload


def write_message(f: BinaryIO, header: dict, payload: bytes = b'') -> None:
    f.write(encode(header, payload))
    f.flush()


def _read_exact(f: BinaryIO, n: int) -> Optional[bytes]:
    parts = []
    got = 0
    while got < n:
        b = f.read(n - got)
        if not b:
            return None
        parts.append(b)
        got += len(b)
    return b''.join(parts)


def read_message(f: BinaryIO) -> Optional[Tuple[dict, bytes]]:
    """The next frame's (header, payload); None when the other side closed the pipe."""
    head = _read_exact(f, _FRAME.size)
    if head is None:
        return None
    hl, pl = _FRAME.unpack(head)
    if hl > MAX_HEADER or pl > MAX_PAYLOAD:
        raise ProtocolError('frame too large (%d, %d)' % (hl, pl))
    h = _read_exact(f, hl)
    p = _read_exact(f, pl) if pl else b''
    if h is None or p is None:
        return None
    try:
        header = json.loads(h.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as e:
        raise ProtocolError('bad header: %s' % e) from None
    if not isinstance(header, dict) or not isinstance(header.get('type'), str):
        raise ProtocolError('a header is a JSON object with a "type"')
    return header, p


def edit_message(e: Any) -> Tuple[dict, bytes]:
    """The frame of a :class:`voiceforge.singer.schedule.Edit`."""
    pcm = np.ascontiguousarray(np.asarray(e.pcm, dtype='<f4'))
    return ({'type': 'edit', 't0': int(e.t0), 'fade': int(e.fade), 'n': int(len(pcm)), 'how': str(e.how)},
            pcm.tobytes())


def edit_from(header: dict, payload: bytes) -> Any:
    """The :class:`voiceforge.singer.schedule.Edit` of an ``edit`` frame."""
    from .schedule import Edit
    n = int(header['n'])
    pcm = np.frombuffer(payload, dtype='<f4')
    if len(pcm) != n:
        raise ProtocolError('edit: %d samples, payload has %d' % (n, len(pcm)))
    return Edit(int(header['t0']), int(header['fade']), pcm.astype(np.float32), str(header.get('how', '')))
