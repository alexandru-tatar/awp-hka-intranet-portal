"""Matrix (Räume und Nachrichten der angemeldeten Person): lesen und Text senden. Beschreibung: README.md in diesem
Ordner."""

from . import errors
from .client import MatrixClient

__all__ = ["MatrixClient", "errors"]
