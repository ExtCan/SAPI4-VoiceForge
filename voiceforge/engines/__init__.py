"""Bridges to the ORIGINAL 1998/99 speech engines (Windows only, 32-bit helper executables).

* :mod:`voiceforge.engines.sapi4` drives ``tools/sapi4render/sapi4render.exe``: the Microsoft
  engine (``msttssyn.dll``: Sam, Mary, Mike and any custom ``.vce``), L&H TruVoice and L&H TTS3000
  through their SAPI 4 interfaces. It can render text to PCM, report phoneme/word events and dump
  the exact synthesis segments the Microsoft engine's front end produced.

Nothing here writes the registry or any system folder; see :mod:`voiceforge.install` for that.
"""

__all__ = ['sapi4']
