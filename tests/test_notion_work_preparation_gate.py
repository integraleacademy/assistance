from __future__ import annotations

from pathlib import Path
from typing import Any

from notion_crm_lib.clients import NotionClient
from notion_crm_lib.core import (
    DEFAULT_DATA_SOURCE_ID,
    TRIGGER_STATUS,
    WORK_PREPARED_AT_PROPERTY,
    WORK_PREPARED_PROPERTY,
    is_eligible_page,
    unique_branch_name_for_page,
)

PAGE_ID = "3c26e0d1-a86e-8192-9950-cdf229ada797"


def rich_text(value: str) -> list[dict[str, Any]]:
    return [{"type": "text", "plain_text": value, "text": {"content": value}}]


def select(value: str) -> dict[str, Any]:
    return {"type": "select", "select": {"name": value}}


def ready_page() -> dict[str, Any]:
    return {
        "id": PAGE_ID,
        "properties": {
            "Pensée": {"type": "title", "title": rich_text("Corriger la fiche CRM")},
            "Domaine": select("Développement web"),
            "Plateforme": select("CRM"),
            "Statut": select("Prêt à coder"),
            "ID automatisation": {"type": "rich_text", "rich_text": []},
            WORK_PREPARED_PROPERTY: {"type": "checkbox", "checkbox": True},
            WORK_PREPARED_AT_PROPERTY: {
                "type": "date",
                "date": {"start": "2026-08-21T08:00:00.000+02:00", "end": None},
            },
        },
    }


def test_new_trigger_is_ready_to_code() -> None:
    assert TRIGGER_STATUS == "Prêt à coder"


def test_work_gate_requires_ready_status_checkbox_and_date() -> None:
    page = ready_page()
    assert is_eligible_page(page)

    page["properties"]["Statut"] = select("À faire")
    assert not is_eligible_page(page)

    page["properties"]["Statut"] = select("Prêt à coder")
    page["properties"][WORK_PREPARED_PROPERTY] = {
        "type": "checkbox",
        "checkbox": False,
    }
    assert not is_eligible_page(page)

    page["properties"][WORK_PREPARED_PROPERTY] = {
        "type": "checkbox",
        "checkbox": True,
    }
    page["properties"][WORK_PREPARED_AT_PROPERTY] = {
        "type": "date",
        "date": None,
    }
    assert not is_eligible_page(page)


def test_work_gate_still_rejects_locked_pages() -> None:
    page = ready_page()
    page["properties"]["ID automatisation"] = {
        "type": "rich_text",
        "rich_text": rich_text("issue:123"),
    }
    assert not is_eligible_page(page)


def test_notion_query_requires_complete_work_preparation() -> None:
    class FakeApi:
        def __init__(self) -> None:
            self.payload: dict[str, Any] = {}

        def json(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
            self.payload = {"method": method, "url": url, **kwargs}
            return {"results": []}

    client = NotionClient("notion-test-token")
    fake_api = FakeApi()
    client.api = fake_api  # type: ignore[assignment]

    assert client.query_ready_pages(DEFAULT_DATA_SOURCE_ID, page_size=3) == []
    filters = fake_api.payload["json"]["filter"]["and"]

    assert {
        "property": "Statut",
        "select": {"equals": "Prêt à coder"},
    } in filters
    assert {
        "property": WORK_PREPARED_PROPERTY,
        "checkbox": {"equals": True},
    } in filters
    assert {
        "property": WORK_PREPARED_AT_PROPERTY,
        "date": {"is_not_empty": True},
    } in filters
    assert {
        "property": "ID automatisation",
        "rich_text": {"is_empty": True},
    } in filters


def test_work_publish_checks_results_and_revalidates_current_head() -> None:
    workflow = Path(".github/workflows/notion-crm-work-pr-publish.yml").read_text(encoding="utf-8")
    gate = workflow.index("needs.test.result == 'success'")
    head = workflow.index('if [ "$current_head" != "$EXPECTED_HEAD" ]')
    assert gate < head < workflow.index("gh pr merge")


def test_refresh_replaces_the_retired_implementation_queue() -> None:
    workflows = Path(".github/workflows")
    assert not (workflows / "notion-crm-queue.yml").exists()
    publish = (workflows / "notion-crm-work-pr-publish.yml").read_text(encoding="utf-8")
    refresh = (workflows / "notion-crm-refresh-open-prs.yml").read_text(encoding="utf-8")
    assert publish.index("gh pr merge") < publish.index("gh workflow run notion-crm-refresh-open-prs.yml")
    assert "workflow_dispatch:" in refresh
    assert "cancel-in-progress: false" in refresh


def test_full_page_id_prevents_branch_collisions() -> None:
    first = "3c06e0d1-a86e-80b7-870e-d1445c5c9996"
    second = "3c06e0d1-a86e-80d5-92dc-da3951db2819"

    assert first.replace("-", "")[:12] == second.replace("-", "")[:12]
    assert unique_branch_name_for_page(first) != unique_branch_name_for_page(second)
    assert unique_branch_name_for_page(first).endswith(first.replace("-", ""))
    assert unique_branch_name_for_page(second).endswith(second.replace("-", ""))
