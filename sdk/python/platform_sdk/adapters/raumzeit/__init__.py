"""Raumzeit (Räume, Belegung, freie Räume), nur lesend. Beschreibung: README.md in diesem Ordner."""

from . import errors
from .client import RaumzeitClient

__all__ = ["RaumzeitClient", "errors"]
