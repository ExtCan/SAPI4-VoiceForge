"""Performance tools for the Microsoft voices: the speech editor's timeline, SAPI-tag export and
prosody transfer ("say it like I said it").

ARCHITECTURE.md section 14, ROADMAP.md B3/B4. Modules:

* :mod:`voiceforge.perform.timeline` - :class:`~voiceforge.perform.timeline.Timeline`: the
  engine's exact synthesis segments of a text (from ``sapi4render --dump-segments``) with words,
  phones and F0 / amplitude points; edits (word pitch, pitch curves, stretching, pauses, emphasis,
  volume); exact rendering with the bit-exact back end; JSON.
* :mod:`voiceforge.perform.tags` - the closest SAPI 4 tagged text (``\\Pit= \\Spd= \\Emp\\ \\Pau=
  \\Vol=``) for a timeline, for live use in MS Agent applications, and a measurement of how close
  the engine's rendering of that text comes to the edited render.
* :mod:`voiceforge.perform.transfer` - :func:`~voiceforge.perform.transfer.from_recording`: align a
  recording with the engine's rendering of the same text and take its timing and intonation.

The morph between two voices lives in :mod:`voiceforge.ms.morph`. Details and measured results:
``docs/PERFORMANCE.md``.
"""
from __future__ import annotations

__all__ = ['Timeline', 'render', 'from_recording', 'to_tagged_text']


def __getattr__(name: str):
    if name in ('Timeline', 'render'):
        from . import timeline
        return getattr(timeline, name)
    if name == 'from_recording':
        from .transfer import from_recording
        return from_recording
    if name == 'to_tagged_text':
        from .tags import to_tagged_text
        return to_tagged_text
    raise AttributeError(name)
