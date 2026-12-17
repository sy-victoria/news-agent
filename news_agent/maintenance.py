"""Offline backup, integrity check, and restore for a news-agent runs directory."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sqlite3
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from uuid import uuid4


MANIFEST = "__backup_manifest__.json"
MAX_FILE_BYTES = 10 * 1024**3
MAX_TOTAL_BYTES = 100 * 1024**3


class _HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def _safe_name(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name and name != MANIFEST and not path.is_absolute()
                and len(path.parts) > 0 and all(part not in {"", ".", ".."} for part in path.parts)
                and "\\" not in name and ":" not in name)


def _snapshot_database(source: Path, target: Path) -> None:
    source_db = sqlite3.connect(f"file:{source.resolve().as_posix()}?mode=ro", uri=True)
    try:
        target_db = sqlite3.connect(target)
        try:
            source_db.backup(target_db)
        finally:
            target_db.close()
    finally:
        source_db.close()


def _check_quiescent(root: Path) -> None:
    for database in root.rglob("jobs.sqlite3"):
        connection = sqlite3.connect(f"file:{database.resolve().as_posix()}?mode=ro", uri=True)
        try:
            running = connection.execute("SELECT COUNT(*) FROM job WHERE status='running'").fetchone()[0]
        finally:
            connection.close()
        if running:
            raise ValueError("Stop running jobs before making an offline backup")


def create_backup(root: Path, archive: Path) -> dict:
    root, archive = root.resolve(), archive.resolve()
    if not root.is_dir() or archive.exists() or archive.is_relative_to(root):
        raise ValueError("Runs directory must exist and archive must be a new path outside it")
    _check_quiescent(root)
    archive.parent.mkdir(parents=True, exist_ok=True)
    pending = archive.with_name(archive.name + "." + uuid4().hex + ".partial")
    try:
        with tempfile.TemporaryDirectory() as temporary:
            snapshots = Path(temporary)
            entries = []
            total = 0
            with tarfile.open(pending, "w:gz") as bundle:
                for source in sorted(root.rglob("*")):
                    if source.is_symlink():
                        raise ValueError(f"Backup cannot include a symlink: {source}")
                    if not source.is_file():
                        continue
                    if source.name.endswith((".sqlite3-wal", ".sqlite3-shm")):
                        continue
                    name = source.relative_to(root).as_posix()
                    if not _safe_name(name):
                        raise ValueError(f"Unsafe backup name: {name}")
                    original = source.stat()
                    archived_source = source
                    if source.name.endswith(".sqlite3"):
                        archived_source = snapshots / (uuid4().hex + ".sqlite3")
                        _snapshot_database(source, archived_source)
                    size = archived_source.stat().st_size
                    if size > MAX_FILE_BYTES:
                        raise ValueError(f"Backup file exceeds size limit: {name}")
                    total += size
                    if total > MAX_TOTAL_BYTES:
                        raise ValueError("Backup exceeds total size limit")
                    info = tarfile.TarInfo(name)
                    info.size, info.mode = size, 0o600
                    with archived_source.open("rb") as input_file:
                        reader = _HashingReader(input_file)
                        bundle.addfile(info, reader)
                    if source == archived_source:
                        after = source.stat()
                        if (original.st_size, original.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                            raise ValueError(f"Source changed during backup: {name}")
                    entries.append({"path": name, "size": size, "sha256": reader.digest.hexdigest()})
                manifest = {"format": 1, "files": entries}
                raw = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
                info = tarfile.TarInfo(MANIFEST)
                info.size, info.mode = len(raw), 0o600
                bundle.addfile(info, io.BytesIO(raw))
        verify_backup(pending)
        pending.replace(archive)
        return manifest
    finally:
        pending.unlink(missing_ok=True)


def verify_backup(archive: Path) -> dict:
    found: dict[str, dict] = {}
    manifest = None
    total = 0
    with tarfile.open(archive, "r:gz") as bundle:
        for member in bundle:
            if not member.isfile() or member.name in found or (member.name != MANIFEST and not _safe_name(member.name)):
                raise ValueError(f"Unsafe or duplicate backup member: {member.name}")
            if member.name == MANIFEST:
                if manifest is not None or member.size > 1_000_000:
                    raise ValueError("Backup manifest is duplicated or too large")
                manifest = json.load(bundle.extractfile(member))
                continue
            if manifest is not None or member.size > MAX_FILE_BYTES:
                raise ValueError("Backup files must precede manifest and stay within size limit")
            total += member.size
            if total > MAX_TOTAL_BYTES:
                raise ValueError("Backup exceeds total size limit")
            digest = hashlib.sha256()
            with bundle.extractfile(member) as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            found[member.name] = {"path": member.name, "size": member.size,
                                  "sha256": digest.hexdigest()}
    if not isinstance(manifest, dict) or manifest.get("format") != 1:
        raise ValueError("Backup manifest is missing or unsupported")
    files = manifest.get("files")
    if not isinstance(files, list) or files != [found[name] for name in found]:
        raise ValueError("Backup manifest differs from archived files")
    return manifest


def restore_backup(archive: Path, destination: Path) -> dict:
    if destination.exists():
        raise ValueError("Restore destination must not exist")
    manifest = verify_backup(archive)
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".news-agent-restore-", dir=destination.parent))
    try:
        with tarfile.open(archive, "r:gz") as bundle:
            for expected in manifest["files"]:
                member = bundle.getmember(expected["path"])
                target = staging.joinpath(*PurePosixPath(member.name).parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                with bundle.extractfile(member) as source, target.open("wb") as output:
                    for chunk in iter(lambda: source.read(1024 * 1024), b""):
                        digest.update(chunk)
                        output.write(chunk)
                if digest.hexdigest() != expected["sha256"] or target.stat().st_size != expected["size"]:
                    raise ValueError(f"Backup member changed during restore: {member.name}")
        if destination.exists():
            raise ValueError("Restore destination appeared during restore")
        staging.replace(destination)
        return manifest
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup")
    backup.add_argument("--runs-dir", type=Path, required=True)
    backup.add_argument("--archive", type=Path, required=True)
    verify = commands.add_parser("verify")
    verify.add_argument("--archive", type=Path, required=True)
    restore = commands.add_parser("restore")
    restore.add_argument("--archive", type=Path, required=True)
    restore.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "backup":
        result = create_backup(args.runs_dir, args.archive)
    elif args.command == "verify":
        result = verify_backup(args.archive)
    else:
        result = restore_backup(args.archive, args.destination)
    print(json.dumps({"format": result["format"], "files": len(result["files"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
