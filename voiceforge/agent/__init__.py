"""MS Agent support: LWV lip-sync audio files and a driver for the installed Agent server.

* :mod:`voiceforge.agent.lwv` reads, writes and validates ``.lwv`` files ("linguistically
  enhanced wave"), the sound files MS Agent characters play with lip-sync
  (``Speak text, "file.lwv"``). Format: ``docs/formats/lwv.md``.
* :mod:`voiceforge.agent.msagent` drives the installed Microsoft Agent 2.0 server through
  ``tools/agentspeak/agentspeak.exe`` (load a character, show it, speak with a TTS mode or a
  sound file, capture frames, hide). This is the "Test in MS Agent" feature.

Both are imported lazily::

    from voiceforge.agent import lwv, msagent
"""
from __future__ import annotations

__all__ = ['lwv', 'msagent']


def __getattr__(name: str):
    if name in __all__:
        import importlib
        return importlib.import_module('.' + name, __name__)
    raise AttributeError(name)
