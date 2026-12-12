"""Private, synthetic CRM archives only."""
from contextlib import closing
import sqlite3

import pytest

from scripts import crm_snapshot as snap


@pytest.fixture
def tree(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "data.json").write_text('{"crm_contacts":[{"id":"test"}]}')
    (source / "crm_desk_users.json").write_text("{}")
    (source / "data.json.bak").write_text("[]")
    (source / "uploads").mkdir()
    (source / "uploads" / "empty").mkdir()
    (source / "uploads" / "piece").write_bytes(b"test bytes")
    return source, tmp_path / "snapshot", tmp_path / "restored"


def hashes(folder):
    return snap.checksums(folder, snap.inventory(folder))


def test_round_trip_with_uncheckpointed_wal(tree):
    source, backup, target = tree
    with closing(sqlite3.connect(source / "wedof.sqlite3")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE receipt (id TEXT)")
        db.execute("INSERT INTO receipt VALUES ('test')")
        db.commit()
        original = hashes(source)
        assert any(k.endswith("-wal") for k in original)
        result = snap.create(source, backup)
        assert result["sqlite"] == result["contacts"] == 1
        snapshot = hashes(backup)
        assert snap.restore(backup, target, result["sha256"])["duplicate_ids"] == 0
        assert original == hashes(source) == hashes(target)
        assert hashes(backup) == snapshot
        with closing(sqlite3.connect(target / "wedof.sqlite3")) as clone:
            assert clone.execute("SELECT id FROM receipt").fetchall() == [("test",)]


@pytest.mark.parametrize("damage", ["missing", "extra", "modified", "manifest", "checksum"])
def test_any_damage_refuses_restore(tree, damage):
    source, backup, target = tree
    digest = snap.create(source, backup)["sha256"]
    piece = backup / "files" / "uploads" / "piece"
    if damage == "missing":
        piece.unlink()
    elif damage == "extra":
        (backup / "files" / "unexpected").touch()
    elif damage == "modified":
        piece.write_bytes(b"test BYTES")
    elif damage == "manifest":
        (backup / "manifest.json").write_text("{}")
    else:
        digest = "0" * 64
    with pytest.raises(ValueError):
        snap.restore(backup, target, digest)
    assert not target.exists()


@pytest.mark.parametrize("path", ["data.json", "crm_desk_users.json", "wedof.sqlite3"])
def test_invalid_source_fails_cleanly(tree, path):
    source, backup, _ = tree
    (source / path).write_bytes(b"broken")
    before = hashes(source)
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        snap.create(source, backup)
    assert before == hashes(source)
    assert not backup.exists()


def test_refuse_overwrite_nested_copy_and_links(tree):
    source, backup, target = tree
    previous = hashes(source)
    digest = snap.create(source, backup)["sha256"]
    with pytest.raises(FileExistsError):
        snap.restore(backup, source, digest)
    with pytest.raises(ValueError):
        snap.restore(backup, backup / "output", digest)
    with pytest.raises(ValueError):
        snap.create(source, source / "output")
    assert previous == hashes(source)
    (source / "uploads" / "link").symlink_to(backup)
    with pytest.raises(ValueError):
        snap.create(source, target)
    assert not target.exists()


def test_detect_writes_during_copy(tree, monkeypatch):
    source, backup, _ = tree
    real = snap.shutil.copyfile
    def raced(src, dst):
        real(src, dst)
        if src.name == "data.json":
            src.write_text("[]")
    monkeypatch.setattr(snap.shutil, "copyfile", raced)
    with pytest.raises(ValueError):
        snap.create(source, backup)
    assert not backup.exists()


def test_legacy_and_duplicate_ids_preserved(tree):
    source, backup, target = tree
    (source / "old.json").write_text('[{"id": "request"}]')
    assert snap.create(source, backup, "old.json")["contacts"] == 0
    (source / "data.json").write_text('{"crm_contacts":[{"id":"test"},{"id":"test"}]}')
    assert snap.create(source, target)["duplicate_ids"] == 1


def test_foreign_key_check(tree):
    source, backup, _ = tree
    with closing(sqlite3.connect(source / "desk.sqlite3")) as db:
        db.executescript("""
            PRAGMA foreign_keys=OFF;
            CREATE TABLE booking (id INTEGER PRIMARY KEY);
            CREATE TABLE item (parent INTEGER REFERENCES booking(id));
            INSERT INTO item VALUES (42);
        """)
    with pytest.raises(ValueError, match="Broken reference"):
        snap.create(source, backup)
    assert not backup.exists()


def test_missing_template_attachment_refuses_validation(tree):
    source, backup, _ = tree
    (source / "data.json").write_text(
        '{"crm_contacts":[],"crm_email_templates":[{"piece_jointe":{"id":"a","nom":"b","taille":2}}]}'
    )
    with pytest.raises(ValueError, match="attachment"):
        snap.create(source, backup)
    path = source / "uploads" / "crm-email-attachments" / "a"
    path.mkdir(parents=True)
    (path / "b").write_bytes(b"ok")
    assert snap.create(source, backup)["attachments"] == 1


def test_orphaned_wal_not_silently_accepted(tree):
    source, backup, _ = tree
    (source / "wedof.sqlite3-wal").write_bytes(b"orphan")
    with pytest.raises(ValueError, match="Orphaned"):
        snap.create(source, backup)
