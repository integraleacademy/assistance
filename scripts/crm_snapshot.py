"""Cold copy of a trusted CRM data directory. No Flask imports, network or live restore."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile


def inventory(root):
    """Refuse unreadable subtrees, special files and symlinks. Include empty directories."""
    entries = {}

    def visit(path):
        info = path.lstat()
        directory = stat.S_ISDIR(info.st_mode)
        if not directory and not stat.S_ISREG(info.st_mode):
            raise ValueError("Unsupported file")
        entries[str(path.relative_to(root))] = (
            directory, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        )
        if directory:
            for child in path.iterdir():
                visit(child)

    visit(root)
    if not entries["."][0]:
        raise ValueError("Expected directory")
    return entries


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def checksums(root, entries):
    return {name: None if meta[0] else sha(root / name) for name, meta in entries.items()}


@contextmanager
def new_directory(source, destination):
    # Existing paths (even empty directories) are never a valid target.
    src, dst = source.resolve(strict=True), destination.resolve()
    if dst.is_relative_to(src) or source.is_symlink() or destination.is_symlink():
        raise ValueError("Unsafe destination or source")
    destination.mkdir(mode=0o700)
    try:
        yield destination
    except BaseException:
        shutil.rmtree(destination)
        raise


def copy_checked(source, destination):
    before = inventory(source)
    for name, meta in before.items():
        if name == ".":
            continue
        if meta[0]:
            (destination / name).mkdir(mode=0o700)
        else:
            shutil.copyfile(source / name, destination / name)
            (destination / name).chmod(0o600)
    digest = checksums(destination, inventory(destination))
    if checksums(source, before) != digest or before != inventory(source):
        raise ValueError("Source changed during copy")
    return digest


def validate(root, filename, entries):
    if not isinstance(filename, str) or Path(filename).name != filename or filename not in entries:
        raise ValueError("Missing CRM file")
    with (root / filename).open(encoding="utf-8") as file:
        data = json.load(file)
    if isinstance(data, list):
        contacts = []
    elif isinstance(data, dict) and isinstance(data.get("crm_contacts"), list):
        contacts = data["crm_contacts"]
    else:
        raise ValueError("Unknown CRM format")
    if any(not isinstance(row, dict) for row in contacts):
        raise ValueError("Invalid contact")
    ids = [row["id"] for row in contacts if row.get("id")]
    templates = (data.get("crm_email_templates") or []) if isinstance(data, dict) else []
    attachments = 0
    for template in templates:
        attachment = template.get("piece_jointe")
        if not attachment:
            continue
        name = f"uploads/crm-email-attachments/{attachment['id']}/{attachment['nom']}"
        if not entries.get(name) or (root / name).stat().st_size != attachment["taille"]:
            raise ValueError("Missing or incomplete template attachment")
        attachments += 1
    databases = 0
    for name, digest in entries.items():
        if digest is None:
            continue
        path = root / name
        if path.name in ("crm_external_users.json", "crm_desk_users.json"):
            with path.open(encoding="utf-8") as file:
                if not isinstance(json.load(file), dict):
                    raise ValueError("Invalid accounts")
        if path.name.endswith(("-wal", "-journal")) and path.name.rsplit("-", 1)[0].endswith((".sqlite", ".sqlite3", ".db")):
            if not entries.get(name.rsplit("-", 1)[0]):
                raise ValueError("Orphaned journal")
        if path.suffix.lower() not in (".sqlite", ".sqlite3", ".db"):
            continue
        # SQLite may checkpoint the WAL on close. Only open a disposable private copy.
        with tempfile.TemporaryDirectory() as temp:
            clone = Path(temp) / "copy.db"
            for suffix in ("", "-wal", "-journal"):
                if name + suffix in entries:
                    shutil.copyfile(root / (name + suffix), Path(str(clone) + suffix))
            with closing(sqlite3.connect(clone)) as db:
                db.execute("PRAGMA trusted_schema = OFF")
                if not db.execute("PRAGMA page_count").fetchone()[0]:
                    raise ValueError("Empty database")
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Damaged database")
                if db.execute("PRAGMA foreign_key_check").fetchone():
                    raise ValueError("Broken reference")
        databases += 1
    return dict(files=sum(value is not None for value in entries.values()), sqlite=databases,
                attachments=attachments, contacts=len(contacts), duplicate_ids=len(ids) - len(set(ids)))


def create(source, destination, filename="data.json"):
    with new_directory(source, destination) as backup:
        payload = backup / "files"
        payload.mkdir(mode=0o700)
        entries = copy_checked(source, payload)
        totals = validate(payload, filename, entries)
        manifest = backup / "manifest.json"
        with manifest.open("x", encoding="utf-8") as out:
            json.dump(dict(version=1, primary=filename, entries=entries), out, sort_keys=True)
        return dict(totals, sha256=sha(manifest))


def verify(backup, expected):
    manifest = backup / "manifest.json"
    if (backup.is_symlink() or manifest.is_symlink() or not manifest.is_file()
            or {item.name for item in backup.iterdir()} != {"files", "manifest.json"}
            or sha(manifest) != expected):
        raise ValueError("Invalid snapshot or digest")
    document = json.loads(manifest.read_text(encoding="utf-8"))
    payload = backup / "files"
    before = inventory(payload)
    entries = checksums(payload, before)
    if document.get("version") != 1 or document.get("entries") != entries:
        raise ValueError("Snapshot changed")
    result = validate(payload, document["primary"], entries)
    if before != inventory(payload):
        raise ValueError("Snapshot changed during validation")
    return result


def restore(backup, destination, expected):
    result = verify(backup, expected)
    with new_directory(backup, destination):
        entries = copy_checked(backup / "files", destination)
        manifest = backup / "manifest.json"
        if entries != json.loads(manifest.read_text(encoding="utf-8"))["entries"] or sha(manifest) != expected:
            raise ValueError("Snapshot changed during restore")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("create", "verify", "restore"):
        command = commands.add_parser(action)
        command.add_argument("source", type=Path)
        if action != "verify":
            command.add_argument("destination", type=Path)
        if action == "create":
            command.add_argument("--primary", default="data.json")
        else:
            command.add_argument("--sha256", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "create":
            result = create(args.source, args.destination, args.primary)
        elif args.action == "verify":
            result = verify(args.source, args.sha256)
        else:
            result = restore(args.source, args.destination, args.sha256)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError) as error:
        parser.exit(1, f"Contrôle interrompu ({type(error).__name__}). Copie non validée.\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
