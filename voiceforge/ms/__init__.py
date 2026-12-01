"""Microsoft SAPI 4 voices (msttssyn.dll 4.0.4.2512: Sam, Mary, Mike and custom voices).

Modules owned here: :mod:`~voiceforge.ms.inventory` (acoustic units), :mod:`~voiceforge.ms.cart`
(PhoneFile, TreeImage, Senone, AltUnits), :mod:`~voiceforge.ms.header` (VcHeader, .cfg variants,
Cdb, mode enumeration), :mod:`~voiceforge.ms.voice` (:class:`MSVoice`, the whole voice) and
:mod:`~voiceforge.ms.project` (the editable ``.vfvoice`` folder format).

``from voiceforge.ms import MSVoice`` is the usual entry point; the class is imported lazily so that
the light modules (header, cart) can be used without loading the rest.
"""
from __future__ import annotations

__all__ = ['MSVoice', 'load_project', 'save_project']


def __getattr__(name: str):
    if name == 'MSVoice':
        from .voice import MSVoice
        return MSVoice
    if name in ('load_project', 'save_project'):
        from . import project
        return getattr(project, name)
    raise AttributeError(name)
