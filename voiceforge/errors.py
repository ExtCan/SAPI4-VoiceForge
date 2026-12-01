"""Exception hierarchy shared by every VoiceForge module."""


class VoiceForgeError(Exception):
    """Base class for all VoiceForge errors."""


class FormatError(VoiceForgeError, ValueError):
    """A file or stream does not have the expected binary/text layout."""


class ValidationError(VoiceForgeError):
    """A voice violates a constraint the original engine relies on.

    ``problems`` holds the individual messages."""

    def __init__(self, message, problems=None):
        super().__init__(message)
        self.problems = list(problems or [])


class EngineError(VoiceForgeError):
    """Driving an original engine (sapi4render / vfharness) failed or is unavailable."""


class InstallError(VoiceForgeError):
    """Installing or uninstalling a voice failed."""
