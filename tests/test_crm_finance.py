from copy import deepcopy
from datetime import datetime
import secrets
from types import SimpleNamespace

import pytest
from flask import Flask

import crm_finance as finance


def test_confirmed_conversions_only():
    item = {"id": "person-name", "statut": "Converti", "converted_at": "2026-03-31T23:10:00Z",
            "prix_vente": "1 456,28 €", "formation": "SSIAP 2", "mail": "private@example.invalid"}
    data = {"crm_contacts": [item, item, dict(item, id="2", prix_vente=0), dict(item, id="3", statut="Perdu"),
                            dict(item, id="4", converted_at=""), dict(item, id="5", prix_vente="à définir")]}
    initial = deepcopy(data)
    result = finance.project(data, datetime(2026, 12, 12, tzinfo=finance.PARIS))
    assert data == initial
    assert len(result["sales"]) == 1
    assert result["sales"][0]["amount"] == 145628
    assert result["sales"][0]["date"] == "2026-04-01"
    assert result["sales"][0]["course"] == "SSIAP 2"
    assert result["excluded"] == 4
    assert "private@" not in str(result) and "person-name" not in str(result)


def test_authenticated_read(monkeypatch):
    app = Flask(__name__)
    legacy = SimpleNamespace(app=app, _load_data_snapshot=lambda: {"crm_contacts": []})
    finance.register(legacy)
    client = app.test_client()
    key = secrets.token_hex(32)
    monkeypatch.delenv("FINANCE_CRM_READ_KEY", raising=False)
    assert client.get(finance.PATH).status_code == 403
    monkeypatch.setenv("FINANCE_CRM_READ_KEY", key)
    assert client.get(finance.PATH).status_code == 403
    assert client.post(finance.PATH).status_code == 405
    response = client.get(finance.PATH, headers={"Authorization": "Bearer " + key})
    assert response.cache_control.no_store and response.get_json()["sales"] == []
    with pytest.raises(ValueError):
        finance.project({}, datetime.now(finance.PARIS))
