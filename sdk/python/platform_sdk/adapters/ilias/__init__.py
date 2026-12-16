"""ILIAS der angemeldeten Person, nur lesend (Kurse, Übersicht, Inhalt, neue Dateien, Datei-Infos, Download). Beschreibung: README.md in diesem Ordner."""

from . import errors
from .client import IliasClient

__all__ = ["IliasClient", "errors"]
