"""Zugang (Mails, Kalender, Kurse mit dem Passwort der Person, das nur der Zugangsdienst kurz öffnet). Beschreibung:
README.md in diesem Ordner."""

from . import errors
from .client import ZugangClient

__all__ = ["ZugangClient", "errors"]
