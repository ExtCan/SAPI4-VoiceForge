"""VoiceForge Studio: a local, offline single-page web app for designing voices.

Start it with ``python -m voiceforge studio`` (or :func:`voiceforge.studio.server.serve`). The
server is the standard library's ``http.server`` bound to 127.0.0.1; the page is plain HTML/CSS/JS
from ``static/`` (no CDN, no build step). Every action is a JSON call under ``/api/``; slow ones
(designing, rendering, adapting, building L&H DLLs) run as background tasks that the page polls.
"""
from __future__ import annotations

__all__ = ['serve', 'make_server', 'Studio']


def __getattr__(name: str):
    if name in __all__:
        from . import server
        return getattr(server, name)
    raise AttributeError(name)
