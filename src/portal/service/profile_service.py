"""ProfileService: das Profilbild einer Person.

Jedes Bild wird neu berechnet: quadratisch zugeschnitten, verkleinert und als WebP gespeichert. Die Originaldatei und ihre
Zusatzdaten (zum Beispiel der Aufnahmeort eines Handyfotos) bleiben nicht erhalten.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Final

from loguru import logger
from PIL import Image, ImageOps

from ..auth.avatars import AvatarStore
from .exceptions import InvalidInputError, NotFoundError
from .session_dto import SessionDTO

#: Größte Datei, die man hochladen kann.
MAX_UPLOAD_BYTES: Final = 8 * 1024 * 1024
#: Kantenlänge des gespeicherten Bildes in Pixeln.
SIZE: Final = 256
#: Mehr Pixel nimmt das Portal nicht an, sonst braucht das Öffnen zu viel Speicher.
MAX_PIXELS: Final = 50_000_000
AVATAR_PATH: Final = "/_portal/profil/bild"


class ProfileService:
    """Liest, speichert und löscht Profilbilder."""

    def __init__(self, store: AvatarStore | None) -> None:
        """:param store: Speicher der Bilder, ``None`` ohne Speicherordner; dann gibt es nur Anfangsbuchstaben"""
        self._store = store

    @property
    def can_change(self) -> bool:
        """Ob Personen ein Bild hochladen können.

        :return: ``True`` mit Speicherordner
        :rtype: bool
        """
        return self._store is not None

    def avatar_url(self, sub: str) -> str | None:
        """Adresse des Bildes einer Person.

        :param sub: Subject des IdP
        :return: Die Adresse oder ``None``, dann zeigt die Seite die Anfangsbuchstaben
        :rtype: str | None
        """
        if self._store is None:
            return None
        key = self._store.key(sub)
        found = self._store.find(key)
        return f"{AVATAR_PATH}/{key}?v={found[1]}" if found else None

    def find_avatar(self, key: str, session: SessionDTO) -> Path:
        """Die Bilddatei: das eigene Bild, für ``platform-admin`` auch die der anderen.

        :param key: Schlüssel aus der Adresse
        :param session: Session der Person, die das Bild ansieht
        :return: Die Datei
        :rtype: Path
        :raises NotFoundError: Falls es das Bild nicht gibt oder die Person es nicht sehen darf
        """
        found = self._store.find(key) if self._store else None
        if found is None or (key != self._store.key(session.sub) and "platform-admin" not in session.roles):
            raise NotFoundError("avatar")
        return found[0]

    def save_avatar(self, data: bytes, session: SessionDTO) -> None:
        """Das eigene Bild ersetzen.

        :param data: Hochgeladene Datei (PNG, JPEG oder WebP)
        :param session: Session der Person
        :raises InvalidInputError: Falls die Datei fehlt, zu groß oder kein lesbares Bild ist
        :raises NotFoundError: Ohne Speicherordner
        """
        if self._store is None:
            raise NotFoundError("avatar")
        if not data:
            raise InvalidInputError("avatar_empty")
        if len(data) > MAX_UPLOAD_BYTES:
            raise InvalidInputError("avatar_too_big")
        self._store.save(session.sub, _square(data))
        logger.info("avatar_saved sub={}", session.sub)

    def remove_avatar(self, sub: str) -> None:
        """Das Bild einer Person löschen.

        :param sub: Subject des IdP
        """
        if self._store is not None:
            self._store.delete(sub)
            logger.info("avatar_removed sub={}", sub)


def _square(data: bytes) -> bytes:
    """Ein Bild quadratisch zuschneiden, verkleinern und ohne Zusatzdaten als WebP ausgeben."""
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
            if image.width * image.height > MAX_PIXELS:
                raise InvalidInputError("avatar_too_big")
            image.draft("RGB", (2 * SIZE, 2 * SIZE))   # große JPEG gleich verkleinert öffnen
            upright = ImageOps.exif_transpose(image).convert("RGBA")
        fitted = ImageOps.fit(upright, (SIZE, SIZE), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (SIZE, SIZE), "white")   # neues Bild: nichts aus der Datei geht mit
        canvas.paste(fitted, mask=fitted)
        out = io.BytesIO()
        canvas.save(out, "WEBP", quality=85)
        return out.getvalue()
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise InvalidInputError("avatar_format") from exc
