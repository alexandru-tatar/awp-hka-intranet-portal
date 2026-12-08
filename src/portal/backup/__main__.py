"""Befehle der Datensicherung im Container: ``python -m portal.backup <befehl>`` (HKA-85).

Aufgerufen von ``hka-app-backup`` auf der VM (extras/compose/vm/backup/), nie direkt:

- ``run``: alle unter ``--src`` eingehängten Volumes sichern, alte Läufe löschen, Statusdatei schreiben
- ``restore``: ein Volume aus einem Lauf zurückspielen (die App ist gestoppt) und die Datenbanken prüfen
- ``verify``: Archive probeweise entpacken und ``PRAGMA integrity_check`` ausführen (AK3)
- ``check-secrets``: zählen, ob ein Archiv Inhalte aus dem Secrets-Ordner enthält (AK4); gibt nie Inhalte aus
- ``list``: Läufe mit Archiven und Größen

Rückgabe: 0 bei Erfolg, 1 bei einem Fehler in der Sache, 2 bei falschem Aufruf, 3 wenn ``restore`` nach dem Löschen
scheitert (das Volume ist dann unvollständig, die App darf nicht starten, HKA-154).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .engine import BackupError, RestoreIncompleteError, latest_archive, read_archive_info, restore_volume, \
    run_backup, run_dirs, scan_for_secrets, secret_patterns, summarize, verify_archive

EXIT_RESTORE_INCOMPLETE = 3
from .status import slug_of_volume


def _archives(out: Path, run: str | None) -> list[Path]:
    """Neuestes Archiv je Volume, oder alle Archive eines Laufs."""
    if run is not None:
        return sorted((out / run).glob("*.tar.gz")) if (out / run).is_dir() else []
    newest: dict[str, Path] = {}
    for run_dir in run_dirs(out):
        for archive in run_dir.glob("*.tar.gz"):
            newest[archive.name] = archive
    return [newest[name] for name in sorted(newest)]


def _cmd_run(args: argparse.Namespace) -> int:
    result = run_backup(args.src, args.out, args.status, keep_days=args.keep_days, trigger=args.trigger,
                        partial=args.partial)
    print(json.dumps(summarize(result), indent=2, ensure_ascii=False))
    return 0 if result.ok else 1


def _cmd_restore(args: argparse.Namespace) -> int:
    if slug_of_volume(args.volume) is None:
        print(f"kein App-Volume: {args.volume}", file=sys.stderr)
        return 2
    archive = latest_archive(args.out, args.volume, args.run)
    if archive is None:
        print(f"keine Sicherung für {args.volume}{' im Lauf ' + args.run if args.run else ''}", file=sys.stderr)
        return 1
    try:
        results = restore_volume(archive, args.dest)
    except RestoreIncompleteError as exc:
        print(f"{args.volume}: {exc}", file=sys.stderr)
        return EXIT_RESTORE_INCOMPLETE
    except BackupError as exc:
        print(f"{args.volume}: {exc}", file=sys.stderr)
        return 1
    print(f"{args.volume}: wiederhergestellt aus {archive.parent.name}/{archive.name}")
    for rel, result in results.items():
        print(f"  PRAGMA integrity_check {rel}: {result}")
    return 0 if all(r == "ok" for r in results.values()) else 1


def _cmd_verify(args: argparse.Namespace) -> int:
    archives = _archives(args.out, args.run)
    if not archives:
        print("keine Sicherung gefunden", file=sys.stderr)
        return 1
    failed = 0
    for archive in archives:
        label = f"{archive.parent.name}/{archive.name}"
        try:
            results = verify_archive(archive)
        except BackupError as exc:
            print(f"{label}: FEHLER {exc}")
            failed += 1
            continue
        bad = {k: v for k, v in results.items() if v != "ok"}
        failed += bool(bad)
        detail = ", ".join(f"{k}: {v}" for k, v in results.items()) or "keine Datenbank"
        print(f"{label}: Prüfsumme ok, {detail}")
    return 1 if failed else 0


def _cmd_check_secrets(args: argparse.Namespace) -> int:
    patterns = secret_patterns(args.secrets)
    if not patterns:
        print("keine Secrets zum Vergleichen gefunden", file=sys.stderr)
        return 2
    archives = _archives(args.out, args.run)
    total = 0
    for archive in archives:
        hits = scan_for_secrets(archive, patterns)
        total += hits
        print(f"{archive.parent.name}/{archive.name}: {hits} Treffer")
    print(f"Geprüft: {len(archives)} Archive gegen {len(patterns)} Muster aus dem Secrets-Ordner, {total} Treffer")
    return 1 if total else 0


def _cmd_list(args: argparse.Namespace) -> int:
    for run_dir in run_dirs(args.out):
        print(run_dir.name)
        for archive in sorted(run_dir.glob("*.tar.gz")):
            try:
                info = read_archive_info(archive)
                print(f"  {archive.name}  {info.size_bytes} Byte  {info.files} Dateien  {len(info.databases)} DB")
            except BackupError:
                print(f"  {archive.name}  (ohne Beschreibung)")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Einstieg.

    :param argv: Argumente ohne Programmnamen
    :return: Rückgabewert
    :rtype: int
    """
    parser = argparse.ArgumentParser(prog="python -m portal.backup", description="Datensicherung der App-Volumes")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="alle eingehängten Volumes sichern")
    p.add_argument("--src", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--status", type=Path, required=True)
    p.add_argument("--keep-days", type=int, default=14)
    p.add_argument("--trigger", choices=("timer", "request", "manual"), default="manual")
    p.add_argument("--partial", action="store_true", help="nur einzelne Apps; andere Einträge bleiben")
    p.set_defaults(func=_cmd_run)

    p = sub.add_parser("restore", help="ein Volume zurückspielen")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--volume", required=True)
    p.add_argument("--run")
    p.add_argument("--dest", type=Path, required=True)
    p.set_defaults(func=_cmd_restore)

    for name, func, help_text in (("verify", _cmd_verify, "Archive prüfen (integrity_check)"),
                                  ("check-secrets", _cmd_check_secrets, "Archive auf Secrets prüfen"),
                                  ("list", _cmd_list, "Läufe auflisten")):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--out", type=Path, required=True)
        if name != "list":
            p.add_argument("--run")
        if name == "check-secrets":
            p.add_argument("--secrets", type=Path, required=True)
        p.set_defaults(func=func)

    args = parser.parse_args(argv)
    if getattr(args, "keep_days", 1) < 1:
        parser.error("--keep-days muss mindestens 1 sein")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
