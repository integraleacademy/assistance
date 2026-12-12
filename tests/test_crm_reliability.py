"""Non-regression tests with a private JSON file and no external deliveries."""
import json
from pathlib import Path
import threading

import pytest

from crm_app import legacy_app as crm


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    path = tmp_path / "crm.json"
    monkeypatch.setattr(crm, "DATA_FILE", str(path))
    monkeypatch.setenv("WEDOF_DB_PATH", str(tmp_path / "journal.sqlite"))
    monkeypatch.setitem(crm.app.config, "TESTING", True)
    monkeypatch.setitem(crm.app.config, "CRM_USE_PUBLIC_CALENDAR", False)
    return path


def staff():
    c = crm.app.test_client()
    with c.session_transaction() as s:
        s["user_email"] = next(e for e, user in crm.USERS.items() if user["role"] == "admin")
    return c


def seed():
    data = crm.load_data()
    data["crm_contacts"] = [dict(id="one", prenom="Test", nom="EXEMPLE", statut="Nouveaux",
                                 formation="APS", activities=[], relances=[], commentaires="")]
    crm.save_data(data)


@pytest.mark.parametrize("broken", [b'{', b'null', b'false', b'\xff'])
def test_bad_primary_never_replaces_good_backup(isolated, broken):
    backup = Path(str(isolated) + ".bak")
    source = b'{"crm_contacts":[{"id":"one"}]}'
    isolated.write_bytes(broken)
    backup.write_bytes(source)
    data = crm.load_data()
    assert data["crm_contacts"][0]["id"] == "one"
    data["other"] = "ok"
    crm.save_data(data)
    assert backup.read_bytes() == source
    assert json.loads(isolated.read_bytes())["other"] == "ok"


def test_invalid_store_cannot_silently_restart_empty(isolated):
    isolated.write_text("{", encoding="utf-8")
    with pytest.raises(RuntimeError):
        crm.load_data()
    assert isolated.read_bytes() == b"{"
    with pytest.raises(RuntimeError):
        crm.save_data({"crm_contacts": []})
    assert isolated.read_bytes() == b"{"


def test_recover_missing_primary_from_backup(isolated):
    Path(str(isolated) + ".bak").write_text('[{"id": "legacy"}]', encoding="utf-8")
    assert crm.load_data()["demandes"] == [{"id": "legacy"}]


def test_interrupted_backup_leaves_previous_copy_intact(isolated, monkeypatch):
    seed()
    backup = Path(str(isolated) + ".bak")
    backup.write_bytes(b'{"version":"earlier"}')

    def partial_copy(source, destination):
        Path(destination).write_bytes(b'{')
        raise OSError("test interrupted copy")

    monkeypatch.setattr(crm.shutil, "copyfile", partial_copy)
    crm.save_data(crm.load_data())
    assert backup.read_bytes() == b'{"version":"earlier"}'
    assert not list(isolated.parent.glob("*.tmp"))


def test_old_list_read_cannot_erase_concurrent_creation(isolated, monkeypatch):
    seed()
    orig = crm._crm_contacts_payload

    def prepare(data):
        result, _ = orig(data)
        assert staff().post("/api/crm/contacts", json={"prenom": "Deux", "force_create": True}).status_code == 201
        return result, True

    monkeypatch.setattr(crm, "_crm_contacts_payload", prepare)
    assert staff().get("/api/crm/contacts").status_code == 200
    assert len(crm.load_data()["crm_contacts"]) == 2


def test_migration_of_open_sheet_does_not_replace_a_newer_edit(isolated, monkeypatch):
    seed()
    original = crm._crm_prepared_read_model
    def raced():
        previous = original()
        fresh = crm.load_data()
        fresh["crm_contacts"][0]["commentaires"] = "Nouvelle note"
        crm.save_data(fresh)
        original()  # A second reader updates the process-wide cache.
        return previous

    monkeypatch.setattr(crm, "_crm_prepared_read_model", raced)
    assert staff().get("/api/crm/contacts/one").status_code == 200
    assert crm.load_data()["crm_contacts"][0]["commentaires"] == "Nouvelle note"


def test_parallel_publication_and_patch_survive(isolated, monkeypatch):
    seed()
    arrived, release = threading.Event(), threading.Event()
    real = crm._crm_add_mention_notifications
    results = []

    def pause(*args, **kwargs):
        arrived.set()
        assert release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(crm, "_crm_add_mention_notifications", pause)
    def publish():
        results.append(staff().post("/api/crm/contacts/one/publications", json={"texte": "Note"}).status_code)
    def edit():
        results.append(staff().patch("/api/crm/contacts/one", json={"commentaires": "Appeler"}).status_code)

    first = threading.Thread(target=publish)
    second = threading.Thread(target=edit)
    first.start()
    assert arrived.wait(5)
    second.start()
    second.join(.3)
    release.set()
    first.join(5)
    second.join(5)
    assert sorted(results) == [200, 201]
    contact = crm.load_data()["crm_contacts"][0]
    assert contact["commentaires"] == "Appeler"
    assert contact["publications"][0]["texte"] == "Note"


def test_secondary_parent_and_edits_survive_separate_writers(isolated):
    seed()
    old = crm.load_data()
    recent = crm.load_data()
    recent["crm_contacts"][0]["nom"] = "NOUVEAU"
    recent["crm_contacts"].append({"id": "two"})
    crm.save_data(recent)
    old["demandes"].append({"id": "request"})
    crm.save_data(old)
    current = crm.load_data()
    assert [row["id"] for row in current["crm_contacts"]] == ["one", "two"]
    assert current["crm_contacts"][0]["nom"] == "NOUVEAU"
    assert current["demandes"][0]["id"] == "request"


def test_noop_notification_does_not_invalidate_every_browser(isolated):
    seed()
    original = crm._data_file_signature()
    assert staff().patch("/api/crm/notifications", json={}).status_code == 200
    assert crm._data_file_signature() == original


@pytest.mark.parametrize("status", ["answered", "no_answer", "reprogrammed"])
def test_completed_followup_is_not_recreated_by_stale_legacy_date(status):
    old = dict(id="old", status=status, scheduled_date="2026-09-04")
    contact = dict(relance_date="2026-09-04", relances=[old])
    crm._crm_ensure_relances(contact)
    assert contact["relance_date"] == ""
    assert len(contact["relances"]) == 1
    assert not crm._crm_ensure_relances(contact)


def test_missing_status_and_noncanonical_date_keep_one_legacy_reminder():
    contact = dict(relance_date="2027-01-05", relances=[
        dict(id="old", scheduled_date="20270105", motif="Recontacter")])
    crm._crm_ensure_relances(contact)
    assert contact["relance_date"] == "2027-01-05"
    item, = contact["relances"]
    assert (item["id"], item["status"], item["motif"]) == ("old", "scheduled", "Recontacter")


def test_busy_reschedule_does_not_drop_the_current_date():
    contact = dict(relance_date="2026-09-04", relances=[
        dict(id="old", status="reprogrammed", scheduled_date="2026-09-04"),
        dict(id="new", status="scheduled", scheduled_date="2027-01-05")])
    crm._crm_ensure_relances(contact)
    assert contact["relance_date"] == "2027-01-05"
    assert len(contact["relances"]) == 2


def test_stale_writes_merge_new_records_but_refuse_conflicting_fields(isolated):
    seed()
    left, right = crm.load_data(), crm.load_data()
    left["crm_contacts"][0]["commentaires"] = "Dossier reçu"
    right["crm_contacts"][0]["commentaires"] = "Dossier incomplet"
    crm.save_data(left)
    saved = isolated.read_bytes()
    with pytest.raises(crm.ConcurrentEdit):
        crm.save_data(right)
    assert isolated.read_bytes() == saved


def test_repeated_save_keeps_concurrent_addition_and_deletion(isolated):
    seed()
    one, two = crm.load_data(), crm.load_data()
    one["crm_contacts"].clear()
    one["demandes"].append({"id": "request1"})
    two["demandes"].append({"id": "request2"})
    crm.save_data(one)
    crm.save_data(two)
    two["demandes"].append({"id": "request3"})
    crm.save_data(two)
    saved = crm.load_data()
    assert not saved["crm_contacts"]
    assert sorted(row["id"] for row in saved["demandes"]) == ["request1", "request2", "request3"]


def test_concurrent_delete_and_edit_never_resurrect_a_contact(isolated):
    seed()
    one, two = crm.load_data(), crm.load_data()
    one["crm_contacts"].clear()
    two["crm_contacts"][0]["nom"] = "AUTRE"
    crm.save_data(one)
    with pytest.raises(crm.ConcurrentEdit):
        crm.save_data(two)
    assert not crm.load_data()["crm_contacts"]


def test_staff_record_is_not_stored_in_shared_cache(isolated):
    seed()
    response = staff().get("/api/crm/contacts/one")
    assert response.status_code == 200 and response.cache_control.no_store
    assert "Cookie" in response.vary
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_browser_can_decline_gzip(isolated):
    seed()
    r = staff().get("/api/crm/bootstrap?section=pistes", headers={"Accept-Encoding": "gzip;q=0, identity"})
    assert not r.headers.get("Content-Encoding")
    assert "Accept-Encoding" in r.vary


def test_read_only_projections_leave_snapshot_and_file_untouched(isolated, monkeypatch):
    seed()
    before = isolated.read_bytes()
    monkeypatch.setattr(crm, "load_data", lambda: pytest.fail("unnecessary copy"))
    assert staff().get("/api/crm/inbound-requests/pending").json == []
    assert crm._secretariat_ai_context("APS")["nom"]
    assert isolated.read_bytes() == before


def test_interrupted_no_answer_delivery_is_never_replayed(isolated, monkeypatch):
    seed()
    data = crm.load_data()
    data["crm_contacts"][0].update(statut="A relancer", relance_date="2027-01-05",
        relances=[dict(id="r1", status="scheduled", scheduled_date="2027-01-05")])
    crm.save_data(data)
    submissions = []

    def lost_receipt(*args, **kwargs):
        submissions.append("accepted")
        if len(submissions) == 1:
            raise TimeoutError("simulated failure after acceptance")
        return {"email": True, "sms": True}

    monkeypatch.setattr(crm, "_crm_send_appointment_followup", lost_receipt)
    path = "/api/crm/contacts/one/relances/r1/sans-reponse"
    payload = {"next_date": "2027-01-12"}
    response = staff().post(path, json=payload)
    assert response.status_code == 502 and "vérifier" in response.json["error"]
    monkeypatch.setattr(crm, "_DATA_CACHE_PAYLOAD", None)  # Simulate a restart.
    response = staff().post(path, json=payload)
    assert submissions == ["accepted"]
    assert response.status_code == 409 and "vérifi" in response.json["error"].lower()
    stored = crm.load_data()["crm_contacts"][0]
    assert stored["relance_date"] == "2027-01-12"
    assert sum(r["status"] == "scheduled" for r in stored["relances"]) == 1


def test_mobile_views_in_a_real_browser(isolated):
    playwright = pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlsplit

    seed()
    client = staff()
    def dispatch(route):
        url = urlsplit(route.request.url)
        if url.netloc != "crm.test":
            return route.abort()
        if route.request.method != "GET":
            return route.fulfill(json={})
        response = client.get(url.path, query_string=url.query)
        route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)

    with playwright.sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).exists():
            pytest.skip("Chromium not installed")
        browser = pw.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("**/*", dispatch)
            page.goto("https://crm.test/crm/pistes")
            search = page.locator("#listSearch")
            search.wait_for()
            assert search.bounding_box()["y"] < 1000
            assert page.locator(".status-kpi").first.bounding_box()["height"] >= 44
            for width in (320, 720, 768, 1024, 1440):
                page.set_viewport_size({"width": width, "height": 920})
                page.goto("https://crm.test/crm/modeles")
                page.locator(".template-grid").wait_for()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors
        finally:
            browser.close()

@pytest.mark.parametrize("prior, change", [(False, 0), (1, 1.0), (0.0, -0.0)])
def test_stale_contact_edit_preserves_exact_json_type(isolated, prior, change):
    seed()
    data = crm.load_data()
    data["crm_contacts"][0]["custom"] = prior
    crm.save_data(data)
    left, right = crm.load_data(), crm.load_data()
    left["crm_contacts"][0]["custom"] = change
    right["crm_contacts"][0]["commentaires"] = "Dossier reçu"
    crm.save_data(left)
    crm.save_data(right)
    contact = crm.load_data()["crm_contacts"][0]
    assert json.dumps(contact["custom"]) == json.dumps(change)
    assert contact["commentaires"] == "Dossier reçu"


def test_recovered_copy_disappearing_never_resets_the_store(isolated):
    backup = Path(str(isolated) + ".bak")
    backup.write_text('{"crm_contacts":[{"id":"one"}]}', encoding="utf-8")
    assert crm.load_data()["crm_contacts"]
    backup.unlink()
    with pytest.raises(crm.UnreadableStore):
        crm.load_data()
    assert not isolated.exists()


def test_from_pending_store_to_503_without_writing(isolated):
    isolated.write_bytes(b'{')
    Path(str(isolated) + ".bak").write_bytes(b'null')
    response = staff().get("/api/crm/inbound-requests/pending")
    assert response.status_code == 503
    assert "Aucune sauvegarde" in response.json["error"]
    assert isolated.read_bytes() == b'{'


def test_slow_traces_use_route_template(caplog):
    with crm.app.test_request_context("/api/crm/contacts/private-id"):
        crm.request.environ["integrale.crm_started_at"] = crm.time.perf_counter() - 2
        crm.report_slow_crm_requests(crm.app.response_class("ok"))
    assert "/api/crm/contacts/<contact_id>" in caplog.text
    assert "private-id" not in caplog.text


def _traces(capsys, caplog):
    captured = capsys.readouterr()
    return captured.out + captured.err + caplog.text


def test_salesforce_submits_without_tracing_the_form(monkeypatch, capsys, caplog):
    from types import SimpleNamespace
    sent = []
    marker = "prospect-confidentiel@example.test"
    monkeypatch.setattr(crm.requests, "post", lambda *a, **k: sent.append(k["data"])
                        or SimpleNamespace(status_code=201, text="provider-private"))
    crm.creer_piste_salesforce({"mail": marker, "formation": "APS"})
    assert len(sent) == 1 and marker in sent[0]["description"]
    logs = _traces(capsys, caplog)
    assert marker not in logs and "provider-private" not in logs


@pytest.mark.parametrize("transport", ["email", "sms"])
@pytest.mark.parametrize("offline", [True, False])
def test_provider_diagnostics_exclude_payloads(monkeypatch, capsys, caplog, transport, offline):
    from types import SimpleNamespace
    monkeypatch.setenv("BREVO_API_KEY", "unit-test")
    monkeypatch.setenv("BREVO_SENDER_EMAIL", "sender@example.test")

    def provider(*a, **k):
        if offline:
            raise OSError("private-marker")
        return SimpleNamespace(status_code=400, text="private-marker")

    monkeypatch.setattr(crm.requests, "post", provider)
    if transport == "email":
        assert not crm._send_email_brevo("qa@example.test", "Test", "Test", "Test")
    else:
        assert not crm.send_sms("+33600000000", "Test")
    assert "private-marker" not in _traces(capsys, caplog)


def test_online_chat_exception_keeps_question_out_of_logs(monkeypatch, capsys, caplog):
    import openai
    monkeypatch.setenv("OPENAI_API_KEY", "unit-test")

    def offline(**kwargs):
        raise RuntimeError("private-response")

    monkeypatch.setattr(openai, "OpenAI", offline)
    response = crm.app.test_client().post("/api/chat", json={"message": "private-question"})
    assert response.status_code == 200 and "indisponible" in response.json["reply"]
    logs = _traces(capsys, caplog)
    assert "private-question" not in logs and "private-response" not in logs


@pytest.mark.parametrize("channel", ["sms", "email"])
def test_uncertain_channel_prevents_retransmission(isolated, monkeypatch, channel):
    import smtplib
    seed()
    data = crm.load_data()
    data["crm_contacts"][0].update(
        statut="A relancer", relance_date="2027-01-05",
        relances=[dict(id="r1", status="scheduled", scheduled_date="2027-01-05")],
        telephone="+33600000000", mail="qa@example.test",
    )
    data["crm_sms_templates"] = [dict(id="t", nom="Pas de réponse relance", contenu="Test")]
    crm.save_data(data)
    sends = []

    class FakeSMTP:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, *args):
            pass

        def send_message(self, message):
            sends.append("email")
            if channel == "email":
                raise smtplib.SMTPServerDisconnected("receipt lost")

    monkeypatch.setenv("SMTP_USER", "sender@example.test")
    monkeypatch.setattr(crm.smtplib, "SMTP_SSL", lambda *a, **k: FakeSMTP())
    monkeypatch.setattr(crm, "_send_email_brevo", lambda *a, **k: sends.append("retry") or True)
    monkeypatch.setattr(crm, "send_sms", lambda *a: sends.append("sms") or (None if channel == "sms" else True))
    url = "/api/crm/contacts/one/relances/r1/sans-reponse"
    payload = {"next_date": "2027-01-12"}
    first = staff().post(url, json=payload)
    assert sends == ["sms", "email"]
    assert first.status_code == 502 and "vérifier" in first.json["error"]
    assert staff().post(url, json=payload).status_code == 409
    assert sends == ["sms", "email"]
    assert crm.load_data()["crm_contacts"][0]["relance_date"] == "2027-01-12"
