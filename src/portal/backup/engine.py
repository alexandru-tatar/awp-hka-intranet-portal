"""Datensicherung der App-Volumes (HKA-85): sichern, prüfen, wiederherstellen, alte Sicherungen löschen.

Läuft auf der VM im Portal-Image (``hka-app-backup`` startet ``python -m portal.backup``), ohne Netz. Jedes App-Volume
ist unter ``<src>/<volume>`` eingehängt, der Backup-Ordner unter ``<out>``.

- **SQLite konsistent:** Datenbanken werden über die Online-Backup-API von SQLite kopiert, nicht als Datei. So ist die
  Kopie auch dann vollständig, wenn die App gerade schreibt. ``-wal``, ``-shm`` und ``-journal`` kommen nicht ins
  Archiv; die Kopie enthält schon alles. Danach prüft ``PRAGMA integrity_check`` die Kopie (AK3).
- **Ein Archiv je Volume und Lauf:** ``<out>/<lauf>/<volume>.tar.gz`` mit ``<volume>.json`` (Inhalt, Prüfsumme).
  Besitzer und Rechte der Dateien bleiben erhalten, damit die App nach dem Wiederherstellen wieder schreiben kann.
- **Aufbewahrung:** Läufe älter als ``keep_days`` werden gelöscht. Die letzte erfolgreiche Sicherung eines Volumes
  bleibt immer, auch wenn sie älter ist (sonst wäre nach längerem Ausfall gar keine Sicherung mehr da).
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tarfile
import tempfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Final, Iterable

from .status import RunInfo, VolumeStatus, iso, now_utc, read_backup_status, slug_of_volume, write_backup_status

SQLITE_MAGIC: Final = b"SQLite format 3\x00"
SIDE_FILES: Final = ("-wal", "-shm", "-journal")
RUN_FORMAT: Final = "%Y%m%dT%H%M%SZ"
# Was beim Lesen eines kaputten ``.tar.gz`` auftreten kann: ``EOFError`` (abgeschnitten) und ``zlib.error`` (kaputter
# gepackter Strom) sind weder ``OSError`` noch ``tarfile.TarError``; ``gzip.BadGzipFile`` ist ein ``OSError``.
READ_ERRORS: Final = (OSError, EOFError, zlib.error, tarfile.TarError)


class BackupError(Exception):
    """Ein Volume konnte nicht gesichert, geprüft oder wiederhergestellt werden."""


class RestoreIncompleteError(BackupError):
    """Ein Fehler beim Wiederherstellen nach dem Löschen: das Volume ist leer oder unvollständig (HKA-154).

    Fehler davor (Prüfsumme, fehlende ``.json``, unlesbares Archiv) lassen das Volume unverändert und sind eine
    gewöhnliche :class:`BackupError`.
    """


@dataclass
class ArchiveInfo:
    """Inhalt eines Archivs, steht als ``<volume>.json`` daneben.

    :ivar volume: Name des Volumes
    :ivar slug: Kurzname der App
    :ivar created_at: Zeitpunkt der Sicherung
    :ivar sha256: Prüfsumme des Archivs
    :ivar size_bytes: Größe des Archivs
    :ivar files: Anzahl Dateien
    :ivar databases: Pfade der SQLite-Datenbanken im Archiv
    :ivar integrity: Ergebnis von ``PRAGMA integrity_check`` je Datenbank
    :ivar root_uid: Besitzer (Benutzer-ID) des Wurzelordners ``/data`` beim Sichern; ``None`` in alten ``.json``
    :ivar root_gid: Gruppe des Wurzelordners; ``None`` in alten ``.json``
    :ivar root_mode: Rechte des Wurzelordners (zum Beispiel ``0o755``); ``None`` in alten ``.json``
    """
    volume: str
    slug: str
    created_at: str
    sha256: str = ""
    size_bytes: int = 0
    files: int = 0
    databases: list[str] = field(default_factory=list)
    integrity: dict[str, str] = field(default_factory=dict)
    root_uid: int | None = None
    root_gid: int | None = None
    root_mode: int | None = None

    @property
    def integrity_ok(self) -> bool:
        """Ob alle Datenbanken die Prüfung bestanden haben.

        :return: ``True`` auch ohne Datenbank
        :rtype: bool
        """
        return all(result == "ok" for result in self.integrity.values())


def is_sqlite(path: Path) -> bool:
    """Ob eine Datei eine SQLite-Datenbank ist (am Dateikopf erkannt, nicht an der Endung).

    :param path: Datei
    :return: ``True`` bei SQLite
    :rtype: bool
    """
    try:
        with path.open("rb") as handle:
            return handle.read(len(SQLITE_MAGIC)) == SQLITE_MAGIC
    except OSError:
        return False


def integrity_check(path: Path) -> str:
    """``PRAGMA integrity_check`` auf einer Datenbank.

    :param path: Datenbank
    :return: ``ok`` oder die erste Meldung von SQLite
    :rtype: str
    """
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return f"error: {exc}"
    first = str(rows[0][0]) if rows else "error: no result"
    return "ok" if first == "ok" and len(rows) == 1 else first[:200]


def copy_sqlite(src: Path, dest: Path) -> None:
    """Datenbank über die Online-Backup-API kopieren: konsistent, auch während die App schreibt.

    :param src: Datenbank im Volume (nur gelesen)
    :param dest: Kopie
    :raises BackupError: Falls SQLite die Datenbank nicht lesen kann
    """
    try:
        _copy_sqlite(src, dest)
    finally:
        _restore_side_file_owner(src)


def _restore_side_file_owner(db: Path) -> None:
    """``-wal``/``-shm``, die SQLite beim Lesen als root angelegt hat, dem Besitzer der Datenbank geben.

    Sonst könnte die App (eigene UID) ihre Datenbank danach nicht mehr öffnen.
    """
    try:
        owner = db.stat()
    except OSError:
        return
    for suffix in SIDE_FILES:
        side = db.with_name(db.name + suffix)
        try:
            st = side.lstat()
            if (st.st_uid, st.st_gid) != (owner.st_uid, owner.st_gid):
                os.chown(side, owner.st_uid, owner.st_gid, follow_symlinks=False)
        except OSError:
            continue


def _copy_sqlite(src: Path, dest: Path) -> None:
    try:
        source = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
        try:
            target = sqlite3.connect(dest)
            try:
                source.backup(target)
                target.execute("PRAGMA journal_mode=DELETE")  # Kopie ohne -wal, eine Datei
            finally:
                target.close()
        finally:
            source.close()
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite: {exc}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _walk(root: Path) -> Iterable[Path]:
    """Alle Einträge unter ``root`` in fester Reihenfolge, ohne Symlinks zu folgen."""
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        base = Path(current)
        for name in dirs:
            yield base / name
        for name in sorted(files):
            yield base / name


def _is_side_file(path: Path) -> bool:
    """``-wal``, ``-shm`` oder ``-journal`` einer SQLite-Datenbank daneben."""
    for suffix in SIDE_FILES:
        if path.name.endswith(suffix):
            main = path.with_name(path.name[: -len(suffix)])
            return main.is_file() and is_sqlite(main)
    return False


def snapshot_volume(src: Path, volume: str, run_dir: Path, *, created_at: datetime) -> ArchiveInfo:
    """Ein Volume in ``<run_dir>/<volume>.tar.gz`` sichern und das Ergebnis prüfen.

    :param src: Eingehängtes Volume
    :param volume: Name des Volumes
    :param run_dir: Ordner des Laufs
    :param created_at: Zeitpunkt des Laufs
    :return: Inhalt des Archivs
    :rtype: ArchiveInfo
    :raises BackupError: Falls das Volume nicht gelesen oder eine Datenbank nicht konsistent kopiert werden kann
    """
    slug = slug_of_volume(volume)
    if slug is None:
        raise BackupError(f"kein App-Volume: {volume}")
    info = ArchiveInfo(volume=volume, slug=slug, created_at=iso(created_at) or "")
    try:
        # Der Wurzelordner steht nicht im Archiv; ohne seinen Besitzer gehört ein neues Volume nach dem Zurückspielen root.
        root = src.stat()
    except OSError as exc:
        raise BackupError(f"lesen nicht möglich: {exc.strerror or exc}") from exc
    info.root_uid, info.root_gid, info.root_mode = root.st_uid, root.st_gid, stat.S_IMODE(root.st_mode)
    archive = run_dir / f"{volume}.tar.gz"
    partial = run_dir / f".{volume}.tar.gz.part"
    with tempfile.TemporaryDirectory(dir=run_dir, prefix=".copy-") as scratch:
        try:
            with tarfile.open(partial, "w:gz", compresslevel=6) as tar:
                for path in _walk(src):
                    rel = path.relative_to(src).as_posix()
                    if path.is_file() and not path.is_symlink() and _is_side_file(path):
                        continue
                    member = tar.gettarinfo(str(path), arcname=rel)
                    if member.isfile() and is_sqlite(path):
                        copy = Path(scratch) / f"{len(info.databases)}.db"
                        copy_sqlite(path, copy)
                        result = integrity_check(copy)
                        info.databases.append(rel)
                        info.integrity[rel] = result
                        member.size = copy.stat().st_size
                        with copy.open("rb") as handle:
                            tar.addfile(member, handle)
                        info.files += 1
                    elif member.isfile():
                        with path.open("rb") as handle:
                            tar.addfile(member, handle)
                        info.files += 1
                    elif member.isdir() or member.issym():
                        tar.addfile(member)
                    # Geräte, FIFOs und Sockets gehören nicht in App-Daten und werden übergangen.
        except OSError as exc:
            partial.unlink(missing_ok=True)
            raise BackupError(f"lesen nicht möglich: {exc.strerror or exc}") from exc
        except BackupError:
            partial.unlink(missing_ok=True)
            raise
    os.chmod(partial, 0o600)
    os.replace(partial, archive)
    info.sha256 = _sha256(archive)
    info.size_bytes = archive.stat().st_size
    meta = run_dir / f"{volume}.json"
    meta.write_text(json.dumps(info.__dict__, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(meta, 0o600)
    return info


def read_archive_info(archive: Path) -> ArchiveInfo:
    """``<volume>.json`` neben einem Archiv lesen.

    :param archive: Archiv ``<volume>.tar.gz``
    :return: Inhalt
    :rtype: ArchiveInfo
    :raises BackupError: Falls die Datei fehlt oder kaputt ist
    """
    meta = archive.with_name(archive.name.removesuffix(".tar.gz") + ".json")
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        return ArchiveInfo(**data)
    except (OSError, ValueError, TypeError) as exc:
        raise BackupError(f"Beschreibung fehlt oder ist kaputt: {meta.name}") from exc


def check_archive(archive: Path) -> ArchiveInfo:
    """Prüfsumme des Archivs prüfen.

    :param archive: Archiv
    :return: Inhalt laut Beschreibung
    :rtype: ArchiveInfo
    :raises BackupError: Falls die Prüfsumme nicht passt
    """
    info = read_archive_info(archive)
    if _sha256(archive) != info.sha256:
        raise BackupError(f"Prüfsumme falsch: {archive.name}")
    return info


def _extract(archive: Path, dest: Path | str, *, tar_filter: str, numeric_owner: bool = False) -> None:
    """Ein Archiv entpacken und jeden Lesefehler als :class:`BackupError` melden (statt als Python-Traceback).

    :param archive: Archiv ``<volume>.tar.gz``
    :param dest: Zielordner
    :param tar_filter: Filter von :meth:`tarfile.TarFile.extractall` (``tar`` oder ``data``)
    :param numeric_owner: Besitzer als Nummern übernehmen
    :raises BackupError: Falls das Archiv abgeschnitten oder sonst nicht lesbar ist
    """
    try:
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(dest, filter=tar_filter, numeric_owner=numeric_owner)
    except READ_ERRORS as exc:
        raise BackupError(f"entpacken nicht möglich: {exc}") from exc


def _read_through(archive: Path, dest: Path) -> None:
    """Ein Archiv einmal ganz lesen, ohne etwas zu schreiben (HKA-154).

    Damit scheitert ein abgeschnittenes oder kaputtes Archiv, bevor ``restore_volume`` das Volume löscht. Gelesen
    werden alle Einträge und danach der Rest des gzip-Stroms; so prüft gzip am Ende auch die eigene Prüfsumme. Jeder
    Eintrag läuft durch denselben Filter wie beim Entpacken (``tar``), damit auch ein verbotener Pfad vor dem Löschen
    auffällt. Es braucht keinen Platz im Container.

    :param archive: Archiv ``<volume>.tar.gz``
    :param dest: Ziel, für das der Filter Pfade prüft
    :raises BackupError: Falls das Archiv nicht vollständig lesbar ist oder einen unzulässigen Eintrag enthält
    """
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                tarfile.tar_filter(member, str(dest))
                if member.isfile():
                    handle = tar.extractfile(member)
                    while handle is not None and handle.read(1 << 20):
                        pass
            while tar.fileobj.read(1 << 20):    # Rest des gzip-Stroms: prüft Länge und Prüfsumme am Ende
                pass
    except READ_ERRORS as exc:
        raise BackupError(f"entpacken nicht möglich: {exc}") from exc


def _restore_root_owner(dest: Path, info: ArchiveInfo) -> None:
    """Besitzer und Rechte des Wurzelordners setzen, wie beim Sichern (HKA-156).

    Der Restore-Container arbeitet als root; in einem neu angelegten Volume gehörte ``/data`` sonst ``root`` und die App
    (zum Beispiel Benutzer 10001) könnte nicht schreiben. Alte Archive ohne diese Angaben lassen den Ordner unverändert.

    :param dest: Eingehängtes Volume
    :param info: Beschreibung des Archivs
    """
    if info.root_uid is not None and info.root_gid is not None:
        os.chown(dest, info.root_uid, info.root_gid)
    if info.root_mode is not None:
        os.chmod(dest, info.root_mode)


def restore_volume(archive: Path, dest: Path) -> dict[str, str]:
    """Ein Archiv in ein (eingehängtes) Volume zurückspielen. Der bisherige Inhalt wird vorher gelöscht.

    Die App muss gestoppt sein (``hka-app-backup restore`` stoppt sie). Prüfsumme und Lesbarkeit des Archivs werden
    **vor** dem Löschen geprüft (HKA-154); bis dahin bleibt das Volume unverändert.

    :param archive: Archiv
    :param dest: Eingehängtes Volume
    :return: Ergebnis von ``PRAGMA integrity_check`` je wiederhergestellter Datenbank
    :rtype: dict[str, str]
    :raises BackupError: Falls die Prüfsumme nicht passt oder das Archiv nicht lesbar ist; das Volume ist unverändert
    :raises RestoreIncompleteError: Falls es nach dem Löschen scheitert (zum Beispiel Platte voll); das Volume ist
        dann leer oder unvollständig
    """
    info = check_archive(archive)
    _read_through(archive, dest)
    try:
        for child in dest.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        # "tar": keine absoluten Pfade, nichts außerhalb von dest, Besitzer bleiben (nur als root wirksam).
        _extract(archive, dest, tar_filter="tar", numeric_owner=True)
        _restore_root_owner(dest, info)
    except (BackupError, OSError) as exc:
        raise RestoreIncompleteError(f"Volume unvollständig, der alte Inhalt ist schon gelöscht: {exc}") from exc
    return {rel: integrity_check(dest / rel) for rel in info.databases}


def verify_archive(archive: Path, *, work_dir: Path | str | None = None,
                   max_database_bytes: int | None = None) -> dict[str, str]:
    """Ein Archiv probeweise lesen und jede Datenbank prüfen, ohne etwas zu ändern (AK3).

    Entpackt wird immer nur **eine** Datenbank auf einmal (Pfade aus ``info.databases``); sie wird geprüft und gleich
    wieder gelöscht. Alle anderen Einträge werden nur gelesen, ebenso der Rest des gzip-Stroms, damit gzip seine
    Prüfsumme am Ende prüft (HKA-155). Das Archiv darf also viel größer sein als der freie Platz im Container
    (``/tmp`` ist ein tmpfs mit 512 MiB, das zum Speicherlimit zählt).

    :param archive: Archiv
    :param work_dir: Ordner für die entpackte Datenbank; ``None`` ist ``/tmp``
    :param max_database_bytes: größte Datenbank, die entpackt wird; ``None`` ist der freie Platz in ``work_dir``
        abzüglich 1 MiB für SQLite-Hilfsdateien (Parameter vor allem für Tests)
    :return: Ergebnis von ``PRAGMA integrity_check`` je Datenbank
    :rtype: dict[str, str]
    :raises BackupError: Falls die Prüfsumme nicht passt, das Archiv kaputt ist oder eine einzelne Datenbank nicht in
        den freien Platz passt („zu groß zum Prüfen“)
    """
    info = check_archive(archive)
    databases = set(info.databases)
    results: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="verify-", dir=work_dir) as tmp:
        try:
            with tarfile.open(archive, "r:gz") as tar:
                for member in tar:
                    if member.name in databases and member.isfile():
                        limit = max_database_bytes if max_database_bytes is not None \
                            else shutil.disk_usage(tmp).free - (1 << 20)
                        if member.size > limit:
                            raise BackupError(f"{member.name}: zu groß zum Prüfen ({member.size} Byte, "
                                              f"Platz für höchstens {max(limit, 0)} Byte)")
                        scratch = Path(tmp) / str(len(results))
                        tar.extract(member, scratch, filter="data")
                        results[member.name] = integrity_check(scratch / member.name)
                        shutil.rmtree(scratch)
                    elif member.isfile():
                        handle = tar.extractfile(member)
                        while handle is not None and handle.read(1 << 20):
                            pass
                while tar.fileobj.read(1 << 20):    # Rest des gzip-Stroms: prüft Länge und Prüfsumme am Ende
                    pass
        except OSError as exc:
            if exc.errno == errno.ENOSPC:
                raise BackupError(f"zu groß zum Prüfen: kein Platz in {work_dir or '/tmp'} ({exc.strerror})") from exc
            raise BackupError(f"entpacken nicht möglich: {exc}") from exc
        except READ_ERRORS as exc:
            raise BackupError(f"entpacken nicht möglich: {exc}") from exc
    return {rel: results.get(rel, "error: nicht im Archiv") for rel in info.databases}


def secret_patterns(secrets_dir: Path) -> list[bytes]:
    """Suchmuster aus den Secret-Dateien: der ganze Inhalt und jede längere Zeile (z. B. aus PEM-Schlüsseln).

    :param secrets_dir: Ordner mit Secrets
    :return: Muster, mindestens 16 Byte lang
    :rtype: list[bytes]
    """
    patterns: set[bytes] = set()
    for path in sorted(secrets_dir.iterdir()):
        if not path.is_file():
            continue
        content = path.read_bytes().strip()
        if len(content) >= 16:
            patterns.add(content)
        for line in content.splitlines():
            line = line.strip()
            if len(line) >= 16 and not line.startswith(b"-----"):
                patterns.add(line)
    return sorted(patterns)


def scan_for_secrets(archive: Path, patterns: list[bytes]) -> int:
    """Zählt Dateien im Archiv, die eines der Muster enthalten (AK4). Gibt nie Inhalte aus.

    :param archive: Archiv
    :param patterns: Muster aus :func:`secret_patterns`
    :return: Anzahl Dateien mit Treffer
    :rtype: int
    """
    hits = 0
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.isfile():
                continue
            handle = tar.extractfile(member)
            data = handle.read() if handle else b""
            if any(p in data for p in patterns):
                hits += 1
    return hits


def run_dirs(out: Path) -> list[Path]:
    """Ordner der Läufe, älteste zuerst.

    :param out: Backup-Ordner
    :return: Ordner
    :rtype: list[Path]
    """
    result = []
    for path in out.iterdir() if out.is_dir() else ():
        try:
            datetime.strptime(path.name, RUN_FORMAT)
        except ValueError:
            continue
        if path.is_dir():
            result.append(path)
    return sorted(result, key=lambda p: p.name)


def latest_archive(out: Path, volume: str, run: str | None = None) -> Path | None:
    """Neuestes Archiv eines Volumes, oder das aus einem bestimmten Lauf.

    :param out: Backup-Ordner
    :param volume: Name des Volumes
    :param run: Lauf (Ordnername), ``None`` für den neuesten
    :return: Archiv oder ``None``
    :rtype: Path | None
    """
    for run_dir in reversed(run_dirs(out)):
        if run is not None and run_dir.name != run:
            continue
        candidate = run_dir / f"{volume}.tar.gz"
        if candidate.is_file():
            return candidate
    return None


def prune(out: Path, keep_days: int, now: datetime) -> list[str]:
    """Läufe älter als ``keep_days`` löschen; das neueste Archiv jedes Volumes bleibt immer.

    :param out: Backup-Ordner
    :param keep_days: Aufbewahrung in Tagen
    :param now: Aktueller Zeitpunkt
    :return: Gelöschte Dateien (relativ zu ``out``)
    :rtype: list[str]
    """
    newest: dict[str, Path] = {}
    for run_dir in run_dirs(out):
        for archive in run_dir.glob("*.tar.gz"):
            newest[archive.name] = archive
    keep = set(newest.values())
    cutoff = now - timedelta(days=keep_days)
    removed: list[str] = []
    for run_dir in run_dirs(out):
        started = datetime.strptime(run_dir.name, RUN_FORMAT).replace(tzinfo=timezone.utc)
        if started >= cutoff:
            continue
        for archive in sorted(run_dir.glob("*.tar.gz")):
            if archive in keep:
                continue
            archive.unlink()
            archive.with_name(archive.name.removesuffix(".tar.gz") + ".json").unlink(missing_ok=True)
            removed.append(f"{run_dir.name}/{archive.name}")
        if not any(run_dir.iterdir()):
            run_dir.rmdir()
    return removed


@dataclass
class RunResult:
    """Ergebnis eines Laufs.

    :ivar run: Name des Laufs (Ordner)
    :ivar archives: Gesicherte Volumes
    :ivar errors: Fehler je Volume
    :ivar removed: Durch die Aufbewahrung gelöschte Archive
    """
    run: str
    archives: dict[str, ArchiveInfo] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """Ob alle Volumes gesichert wurden und alle Datenbanken die Prüfung bestanden haben.

        :return: ``True`` ohne Fehler
        :rtype: bool
        """
        return not self.errors


def run_backup(src_root: Path, out: Path, status_file: Path, *, keep_days: int, trigger: str = "manual",
               partial: bool = False, clock: Callable[[], datetime] = now_utc) -> RunResult:
    """Alle unter ``src_root`` eingehängten App-Volumes sichern, alte Läufe löschen, Statusdatei schreiben.

    :param src_root: Ordner mit je einem Unterordner pro Volume (Name = Volume)
    :param out: Backup-Ordner
    :param status_file: Statusdatei für das Portal
    :param keep_days: Aufbewahrung in Tagen
    :param trigger: ``timer``, ``request`` oder ``manual``
    :param partial: ``True``, wenn nur einzelne Apps gesichert werden (andere Einträge bleiben unverändert)
    :param clock: Uhr, für Tests
    :return: Ergebnis
    :rtype: RunResult
    """
    started = clock()
    volumes = sorted(p.name for p in src_root.iterdir() if p.is_dir() and slug_of_volume(p.name))
    status = read_backup_status(status_file)
    status.keep_days = keep_days
    status.running = {"started_at": iso(started), "slugs": sorted({slug_of_volume(v) for v in volumes})}
    write_backup_status(status_file, status)

    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    result = RunResult(run=started.strftime(RUN_FORMAT))
    run_dir = out / result.run
    run_dir.mkdir(mode=0o700, exist_ok=True)
    for volume in volumes:
        entry = status.volumes.get(volume) or VolumeStatus(slug=slug_of_volume(volume) or "")
        entry.last_attempt_at = clock()
        try:
            info = snapshot_volume(src_root / volume, volume, run_dir, created_at=started)
            if not info.integrity_ok:
                bad = ", ".join(f"{k}: {v}" for k, v in info.integrity.items() if v != "ok")
                raise BackupError(f"integrity_check fehlgeschlagen ({bad})")
        except BackupError as exc:
            result.errors[volume] = str(exc)
            entry.ok, entry.error = False, str(exc)[:300]
        else:
            result.archives[volume] = info
            entry.ok, entry.error = True, None
            entry.last_ok_at, entry.run = started, result.run
            entry.size_bytes, entry.files = info.size_bytes, info.files
            entry.databases = len(info.databases)
            entry.integrity = "ok" if info.databases else "none"
        status.volumes[volume] = entry
    # Ein fehlgeschlagenes Archiv darf nicht als neueste Sicherung gelten.
    for volume in result.errors:
        (run_dir / f"{volume}.tar.gz").unlink(missing_ok=True)
        (run_dir / f"{volume}.json").unlink(missing_ok=True)
    if not any(run_dir.iterdir()):
        run_dir.rmdir()
    if not partial:
        for gone in set(status.volumes) - set(volumes):
            if latest_archive(out, gone) is None:
                del status.volumes[gone]
    result.removed = prune(out, keep_days, started)
    status.running = None
    status.last_run = RunInfo(started_at=started, finished_at=clock(), ok=result.ok, trigger=trigger,
                              volumes_ok=len(result.archives), volumes_failed=len(result.errors))
    write_backup_status(status_file, status)
    return result


def summarize(result: RunResult) -> dict:
    """Ergebnis eines Laufs für die Ausgabe (ohne Inhalte).

    :param result: Ergebnis
    :return: JSON-fähiges Objekt
    :rtype: dict
    """
    return {
        "run": result.run,
        "ok": result.ok,
        "volumes": {
            name: {"size_bytes": info.size_bytes, "files": info.files, "databases": len(info.databases),
                   "integrity": "ok" if info.integrity_ok else "failed"}
            for name, info in result.archives.items()
        },
        "errors": result.errors,
        "removed": result.removed,
    }
