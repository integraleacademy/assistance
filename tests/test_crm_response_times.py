"""Operation counts and correctness invariants for the CRM hot paths."""
import datetime
import io
import json

import pytest

from crm_app import legacy_app as crm
from crm_read_cache import LastProjection
from crm_storage_snapshot import WorkingData, write_compact_json


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(crm, "DATA_FILE", str(tmp_path / "crm.json"))
    monkeypatch.setenv("WEDOF_DB_PATH", str(tmp_path / "empty.sqlite"))
    monkeypatch.setattr(crm, "_CRM_PROJECTIONS", LastProjection())
    monkeypatch.setitem(crm.app.config, "TESTING", True)
    monkeypatch.setitem(crm.app.config, "CRM_USE_PUBLIC_CALENDAR", False)
    data = crm.load_data()
    data["crm_contacts"] = [dict(id="demo", prenom="Test", nom="EXEMPLE", statut="Nouveaux",
                                 formation="APS", activities=[], updated_at="2026-10-12T10:00:00Z")]
    crm.save_data(data)
    client = crm.app.test_client()
    with client.session_transaction() as session:
        session["user_email"] = next(e for e, user in crm.USERS.items() if user["role"] == "admin")
    return client


@pytest.mark.parametrize("data", [
    {}, {"": [], 'clé"': [{"a": 0.0, "b": -0.0, "c": 1.0, "d": True, "e": None}, "🎓\n"]},
    {"x": {"1": ["été", False, {}]}, "numbers": [1, 2, 3], "pair": (False, None)},
    {3: ["nonstring"], "a": None}, [1, 2, 3],
])
def test_stream_preserves_compact_json_bytes(data):
    output = io.StringIO()
    write_compact_json(data, output)
    assert output.getvalue() == json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def test_each_large_history_is_encoded_separately():
    rows = [{"id": i, "preview": "a" * 2048} for i in range(50)]
    writes = []

    class Sink:
        def write(self, text):
            writes.append(len(text))

    write_compact_json({"crm_contacts": rows}, Sink())
    assert max(writes) < 2200
    assert len([n for n in writes if n >= 2048]) == len(rows)
    assert len(writes) < 3 * len(rows)


def test_failed_serialization_never_replaces_primary(client):
    from pathlib import Path
    path = Path(crm.DATA_FILE)
    before = path.read_bytes()
    data = crm.load_data()
    data["crm_contacts"].append({"invalid": object()})
    with pytest.raises(TypeError):
        crm.save_data(data)
    assert path.read_bytes() == before
    assert not list(path.parent.glob("*.tmp"))
    assert len(crm.load_data()["crm_contacts"]) == 1


def test_mutable_copies_isolate_nested_rows_and_preserve_aliases():
    event = {"notes": ["original"]}
    base = {"history": [event], "reference": event}
    mutable = WorkingData(base)
    mutable["reference"]["notes"].append("local")
    assert mutable["history"][0]["notes"] == ["original", "local"]
    assert WorkingData(base)["history"][0]["notes"] == ["original"]


def test_defaults_require_no_writes_but_become_durable_on_edit(client, monkeypatch):
    path = "/api/crm/contacts/demo"
    data = crm.load_data()
    data["crm_contacts"][0]["prix_vente"] = "1489"
    crm.save_data(data)
    signature = crm._data_file_signature()
    with monkeypatch.context() as patch:
        patch.setattr(crm, "save_data", lambda *_: pytest.fail("unexpected save while opening"))
        first = client.get(path).get_json()
        assert first["prix_vente"] == "1489"
        assert first["relances"] == [] and first["statut_secondaire"] == ""
        assert client.get(path).get_json() == first
    assert signature == crm._data_file_signature()
    assert "tags" not in crm.load_data()["crm_contacts"][0]
    saved = client.patch(path, json={"commentaires": "une seule note"}).get_json()
    contact = crm.load_data()["crm_contacts"][0]
    assert contact["commentaires"] == "une seule note"
    assert contact["prix_vente"] == saved["prix_vente"] == first["prix_vente"]
    assert contact["status_changed_at"] == first["status_changed_at"]
    assert contact["statut_secondaire"] == ""
    assert len([a for a in contact["activities"] if a["kind"] == "suivi"]) == 1


def test_note_only_patch_cannot_introduce_a_sale_price(client):
    assert client.patch("/api/crm/contacts/demo", json={"commentaires": "note"}).status_code == 200
    assert "prix_vente" not in crm.load_data()["crm_contacts"][0]


def test_price_migration_still_persists_on_open(client):
    contact = client.get("/api/crm/contacts/demo").get_json()
    assert contact["prix_vente"] == crm._crm_default_sale_price(contact)
    assert crm.load_data()["crm_contacts"][0]["prix_vente"] == contact["prix_vente"]


def test_legacy_followups_are_still_persisted_once_with_custom_price(client):
    data = crm.load_data()
    data["crm_contacts"][0].update(prix_vente="1234", relance_date="2027-01-11")
    crm.save_data(data)
    path = "/api/crm/contacts/demo"
    first = client.get(path).get_json()
    stamp = crm._data_file_signature()
    actual = crm.load_data()["crm_contacts"][0]
    assert actual["prix_vente"] == "1234"
    assert len(actual["relances"]) == 1
    assert actual["relances"] == first["relances"] == client.get(path).get_json()["relances"]
    assert stamp == crm._data_file_signature()


def test_never_defer_business_changes_or_conversions():
    for changes in ({"prix_vente": 1700}, {"statut": "En cours"}, {"activities": [{"id": "a"}]}):
        source = dict(prix_vente="1300", statut="Nouveaux", activities=[])
        assert not crm._crm_only_missing_defaults(source, dict(source, tags="", **changes))
    assert not crm._crm_only_missing_defaults({"statut": "Converti"}, {"statut": "Converti", "tags": ""})


def test_reuse_across_minutes_but_recheck_scores_and_data(client):
    snapshot = crm._load_data_snapshot()
    first = crm._crm_prepare_read_snapshot(snapshot, (1, None, 100))
    second = crm._crm_prepare_read_snapshot(snapshot, (1, None, 101))
    assert first["crm_contacts"] is second["crm_contacts"]
    assert first["_crm_read_revision"] != second["_crm_read_revision"]
    summaries = crm._crm_workspace_contacts(first, "pistes")
    assert crm._crm_workspace_contacts(second, "contacts") is summaries
    scored = dict(snapshot, crm_cnaps_scoring_snapshots={"demo": {"raw_status": "ACCEPTÉ"}})
    third = crm._crm_prepare_read_snapshot(scored, (2, None, 101))
    assert crm._crm_workspace_contacts(third, "pistes") is not summaries
    for data, key in [(snapshot, (1, None, 105)), (snapshot, (1, "other", 105)),
                      (dict(snapshot, crm_contacts=[]), (2, "other", 105))]:
        updated = crm._crm_prepare_read_snapshot(data, key)
        assert updated["crm_contacts"] is not third["crm_contacts"]
        third = updated


def test_appointments_and_paris_midnight_expire_projection(client, monkeypatch):
    real = datetime.datetime

    class Clock(real):
        stamp = "2026-12-13T21:59:00Z"

        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(cls.stamp).astimezone(tz)

    snapshot = dict(crm._load_data_snapshot(), secretariat_demandes=[
        {"type": "autre", "id": "call", "crm_contact_id": "demo", "nom": "EXEMPLE"}],
        crm_calendly_appointments=[
            {"id": "a", "contact_id": "demo", "name": "Appel", "start_time": "2026-12-13T22:00:00"},
            {"id": "b", "contact_id": "demo", "name": "Appel", "start_time": "2026-12-13T22:15:00Z"},
            {"id": "c", "start_time": "invalid"}])
    monkeypatch.setattr(crm.datetime, "datetime", Clock)
    early = crm._crm_prepare_read_snapshot(snapshot, (1, None, 100))
    assert early["secretariat_demandes"][0]["rdv_time"] == "23:00"
    Clock.stamp = "2026-12-13T22:00:00Z"
    later = crm._crm_prepare_read_snapshot(snapshot, (1, None, 101))
    assert later["secretariat_demandes"][0]["rdv_time"] == "23:15"
    Clock.stamp = "2026-12-13T22:59:00Z"
    previous = crm._crm_prepare_read_snapshot(snapshot, (1, None, 102))
    assert previous["crm_contacts"][0]["statut"] == "RDV programmé"
    Clock.stamp = "2026-12-13T23:00:00Z"
    following = crm._crm_prepare_read_snapshot(snapshot, (1, None, 103))
    assert following["crm_contacts"][0]["statut"] == "Nouveaux"


def test_meta_lookups_use_one_pass_and_first_matching_id(monkeypatch):
    first, duplicate = {"id": "one"}, {"id": "one"}
    visits = []

    class Contacts(list):
        def __iter__(self):
            visits.append(1)
            return super().__iter__()

    data = {"crm_contacts": Contacts([first, duplicate]),
            "crm_meta_lead_submissions": [{"contact_id": "one", "raw_payload": {}}] * 25}
    seen = []
    monkeypatch.setattr(crm, "_meta_apply_contact_answers", lambda row, *a, **k: (seen.append(row), None))
    crm._crm_backfill_meta_submissions(data)
    assert len(visits) == 1
    assert len(seen) == 25 and all(row is first for row in seen)
