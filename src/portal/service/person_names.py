"""Was sich aus Name und Subject einer Person ablesen lässt: Anfangsbuchstaben und RZ-Kürzel."""

from __future__ import annotations

from typing import Final

#: So beginnt in Keycloak das Subject eines Kontos aus dem LDAP der Hochschule (``importEnabled: false``):
#: ``f:<Nummer der LDAP-Anbindung>:<Benutzername>``. Der Benutzername ist das RZ-Kürzel (``sAMAccountName``).
LDAP_PREFIX: Final = "f:"
#: Testpersonen bei ``auth_mode: dev``.
DEV_PREFIX: Final = "dev:"


def initials(name: str) -> str:
    """Ein bis zwei Anfangsbuchstaben für das Namensfeld.

    :param name: Anzeigename
    :return: Anfangsbuchstaben des ersten und letzten Namens, ohne Titel wie ``Prof.``
    :rtype: str
    """
    words = [w for w in name.split() if w[0].isalpha() and not w.endswith(".")]
    return (words[0][0] + (words[-1][0] if len(words) > 1 else "")).upper() if words else name[:1].upper()


def account_name(sub: str) -> str | None:
    """RZ-Kürzel einer Person.

    :param sub: Subject des IdP
    :return: Das Kürzel, ``None`` bei Konten, die nicht aus dem LDAP der Hochschule kommen
    :rtype: str | None
    """
    if sub.startswith(LDAP_PREFIX):
        return sub.split(":", 2)[2] or None if sub.count(":") >= 2 else None
    return sub.removeprefix(DEV_PREFIX) or None if sub.startswith(DEV_PREFIX) else None
