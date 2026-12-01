"""VoiceForge test suite (unittest). Run everything with ``python run_tests.py`` (``--fast`` skips the
tests that drive the original engines), or one module with ``python -m unittest tests.test_cli -v``.

Environment: VOICEFORGE_FAST=1 skips engine-heavy tests; VOICEFORGE_PACK / VOICEFORGE_EXTRACTED point
at the pack when VoiceForge does not sit inside it. Tests never install anything.
"""
