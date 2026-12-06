"""VoiceForge: decompile the 1999 MS Agent Beginner Pack text-to-speech voices and make new ones.

Two voice families are covered:

* Microsoft SAPI 4 voices (``msttssyn.dll`` 4.0.4.2512: Sam, Mary, Mike). The ``.vce`` / ``.cfg``
  compound files are read and written stream for stream (:mod:`voiceforge.ms`). New voices built
  here are loaded and spoken by the ORIGINAL engine, so MS Agent characters can use them.
* Lernout & Hauspie TTS3000 voice-font DLLs in 9 languages (:mod:`voiceforge.lh`): the segment
  database is decoded and re-encoded bit for bit, and patched DLLs are written.

Entry points::

    python -m voiceforge --help              # command line (voiceforge.cli)
    python -m voiceforge studio              # local web app (voiceforge.studio)

    >>> from voiceforge import MSVoice, speak, presets, apply_design
    >>> kid = apply_design(MSVoice.stock('mary'), presets.get('child', name='Kiddo'))
    >>> pcm, rate = speak(kid, 'Hello there!')

The heavy modules are imported lazily, so ``import voiceforge`` stays cheap. numpy is the only
third-party dependency.
"""
from __future__ import annotations

__version__ = '1.1.0'

__all__ = [
    '__version__', 'MSVoice', 'VoiceFont', 'VoiceDesign', 'apply_design', 'speak', 'synthesize',
    'load_project', 'save_project', 'presets', 'VoiceForgeError', 'FormatError', 'ValidationError',
    'EngineError', 'InstallError',
]

# name -> (module, attribute or None for the module itself)
_LAZY = {
    'MSVoice': ('voiceforge.ms.voice', 'MSVoice'),
    'VoiceFont': ('voiceforge.lh.voicefont', 'VoiceFont'),
    'VoiceDesign': ('voiceforge.ms.transform', 'VoiceDesign'),
    'apply_design': ('voiceforge.ms.transform', 'apply_design'),
    'speak': ('voiceforge.ms.pipeline', 'speak'),
    'synthesize': ('voiceforge.ms.pipeline', 'synthesize'),
    'load_project': ('voiceforge.ms.project', 'load_project'),
    'save_project': ('voiceforge.ms.project', 'save_project'),
    'presets': ('voiceforge.ms.presets', None),
    'VoiceForgeError': ('voiceforge.errors', 'VoiceForgeError'),
    'FormatError': ('voiceforge.errors', 'FormatError'),
    'ValidationError': ('voiceforge.errors', 'ValidationError'),
    'EngineError': ('voiceforge.errors', 'EngineError'),
    'InstallError': ('voiceforge.errors', 'InstallError'),
}


def __getattr__(name: str):
    if name in _LAZY:
        import importlib
        mod_name, attr = _LAZY[name]
        mod = importlib.import_module(mod_name)
        value = mod if attr is None else getattr(mod, attr)
        globals()[name] = value
        return value
    raise AttributeError('module %r has no attribute %r' % (__name__, name))


def __dir__():
    return sorted(set(globals()) | set(_LAZY))
