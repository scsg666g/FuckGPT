"""Local record maintenance only. Never start background workers here."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert, inspect, text
from sqlmodel import Session, select

from api import accounts, mailboxes, tasks
from application.tasks import append_task_event
from core import db, mailbox_store
from core.mailbox_lifecycle import MailboxAllocationLifecycle


@pytest.fixture()
def records(monkeypatch, tmp_path):
    for name in ("MAILBOX_ACCOUNTS_FILE", "MAILBOX_ADDRESSES_FILE", "ACCOUNT_MAILBOX_LINKS_FILE"):
        monkeypatch.setattr(mailbox_store, name, tmp_path / name)
    app = FastAPI()
    app.include_router(accounts.router)
    app.include_router(mailboxes.router)
    app.include_router(tasks.router)
    with db.engine.begin() as conn:
        conn.execute(insert(db.AccountModel.__table__), [
            dict(id=i, platform="test", email=f"{i}@example.org", password="") for i in range(1, 403)
        ])
        conn.execute(insert(db.MailboxProviderAccountModel.__table__), dict(
            id=1, provider_name="test", login_identifier="owner",
        ))
        conn.execute(insert(db.MailboxResourceModel.__table__), [
            dict(id=i, provider_account_id=1, provider_name="api_mailbox" if i == 3 else "test",
                 resource_identifier=str(i), address=f"box_{i}@example.org", status=status,
                 metadata_json='{"hidden":"not-for-lists"}')
            for i, status in enumerate(("bound", "archived", "available", "pending_review"), start=1)
        ])
        conn.execute(insert(db.MailboxAllocationModel.__table__), [
            dict(id=name, resource_id=1, attempt_id=name, account_id=1, status="succeeded")
            for name in ("first", "last")
        ])
        conn.execute(insert(db.MailboxAccountLinkModel.__table__), dict(
            resource_id=1, allocation_id="last", account_id=1, account_id_snapshot=1,
            account_email="linked@example.org",
        ))
        conn.execute(insert(db.AccountPushDeliveryModel.__table__), dict(account_id=1, target_key="test"))
    with TestClient(app) as client:
        yield client


def test_batch_delete_deduplicates_and_preserves_history(records):
    response = records.post("/accounts/batch-delete", json={"ids": [*range(1, 402), 1, 999]})
    assert response.json() == {"deleted": 401, "missing_ids": [999], "failed_ids": [], "error": ""}
    with Session(db.engine) as session:
        assert session.exec(select(db.AccountModel.id)).all() == [402]
        assert session.get(db.MailboxResourceModel, 1).status == "archived"
        link = session.exec(select(db.MailboxAccountLinkModel)).one()
        assert link.account_id is None and link.account_id_snapshot == 1 and link.archived_at
        assert session.exec(select(db.MailboxAllocationModel.account_id)).all() == [None, None]
        assert not session.exec(select(db.AccountPushDeliveryModel)).all()
    assert records.delete("/accounts/1").status_code == 404
    for invalid in ([], [True], [0], [2**63]):
        assert records.post("/accounts/batch-delete", json={"ids": invalid}).status_code == 422


def test_failed_batch_rolls_back_archive_and_reports_unfinished_ids(records):
    with db.engine.begin() as conn:
        conn.execute(text("""
            CREATE TRIGGER reject_account BEFORE DELETE ON accounts WHEN OLD.id = 1
            BEGIN SELECT RAISE(ABORT, 'test rollback'); END
        """))
    result = records.post("/accounts/batch-delete", json={"ids": [*range(2, 402), 1, 402]}).json()
    assert result["deleted"] == 400
    assert result["failed_ids"] == [1, 402]
    assert result["error"]
    with Session(db.engine) as session:
        assert set(session.exec(select(db.AccountModel.id))) == {1, 402}
        assert session.get(db.MailboxResourceModel, 1).status == "bound"
        assert session.get(db.MailboxAllocationModel, "last").account_id == 1
        link = session.exec(select(db.MailboxAccountLinkModel)).one()
        assert link.account_id == 1 and link.archived_at is None


def test_summary_paging_filters_and_select_all(records, monkeypatch):
    def no_full_scan(*args, **kwargs):
        pytest.fail("paged list must not materialize every resource")
    monkeypatch.setattr(MailboxAllocationLifecycle, "list_resources", no_full_scan)
    url = "/mailboxes/resources?summary=true&page=1&page_size=1"
    data = records.get(url).json()
    assert data["total"] == 3
    assert data["counts"] == {"available": 1, "bound": 1, "archived": 1, "pending_review": 1}
    assert data["providers"] == ["api_mailbox", "test"]
    assert [item["id"] for item in data["items"]] == ["mbr_3"]
    assert "metadata" not in data["items"][0]
    assert records.get(url + "&status=archived").json()["items"][0]["id"] == "mbr_2"
    assert records.get(url + "&status=outside_api_pool").json()["total"] == 1
    assert records.get(url + "&search=%25").json()["total"] == 0
    linked = records.get(url + "&search=LINKED").json()["items"][0]
    assert linked["allocation_id"] == "last" and linked["chatgpt_account_id"] == 1
    second = records.get(url.replace("page=1", "page=2")).json()["items"][0]
    assert second["id"] != "mbr_3"
    selected = records.get(url + "&provider=test&select_all=true").json()
    assert {item["id"] for item in selected["items"]} == {"mbr_1", "mbr_4"}
    assert records.get("/mailboxes/resources?page=0").status_code == 422
    assert records.get("/mailboxes/resources?page=1&page_size=201").status_code == 422


def test_existing_database_gets_indexes_on_startup():
    # Only exercise the schema work, with background services stopped.
    indexes = {
        "tasks": "ix_tasks_created_id",
        "mailbox_resources": "ix_mailbox_resources_updated_id",
        "mailbox_allocations": "ix_mailbox_allocations_latest",
    }
    with db.engine.begin() as conn:
        for name in indexes.values():
            conn.exec_driver_sql(f"DROP INDEX {name}")
    db.init_db()
    db.init_db()
    for table, name in indexes.items():
        assert name in {index["name"] for index in inspect(db.engine).get_indexes(table)}


def test_page_preserves_json_only_addresses_and_deduplicates(records):
    mailbox_store.MAILBOX_ACCOUNTS_FILE.write_text(json.dumps([{"id": "old", "provider": "test"}]))
    mailbox_store.MAILBOX_ADDRESSES_FILE.write_text(json.dumps([
        {"id": "legacy", "mailbox_account_id": "old", "address": "legacy@example.org"},
        {"id": "duplicate", "mailbox_account_id": "old", "address": "BOX_1@example.org"},
    ]))
    data = records.get("/mailboxes/resources?page=1&summary=true").json()
    assert data["total"] == 4
    assert [item["id"] for item in data["items"]][:2] == ["mbr_3", "legacy"]
    assert all("metadata" not in item for item in data["items"])


def test_task_selection_and_delete_protects_active_and_new_tasks(records):
    states = ["failed"] * 405 + ["running", "pending", "cancel_requested", "claimed", "cancelled"]
    with db.engine.begin() as conn:
        conn.execute(insert(db.TaskModel.__table__), [
            dict(id=str(i), platform="test" if i else "other", type="example", status=state)
            for i, state in enumerate(states)
        ])
        conn.execute(insert(db.TaskEventModel.__table__), [dict(task_id=str(i)) for i in range(len(states))])
    ids = records.get("/tasks/deletable-ids?status=failed&platform=test&type=example").json()["ids"]
    assert set(ids) == {str(i) for i in range(1, 405)}
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE tasks SET status='succeeded' WHERE id='405'"))
    result = records.post("/tasks/batch-delete", json={"ids": [*ids, "1", "406", "407", "408", "missing"]}).json()
    assert result["deleted"] == 404 and result["missing"] == 1
    assert set(result["protected_ids"]) == {"406", "407", "408"}
    assert records.delete("/tasks/406").status_code == 409
    assert records.delete("/tasks/409").status_code == 200
    assert records.delete("/tasks/409").status_code == 404
    assert append_task_event("409", "late final state") == {}
    assert records.post("/tasks/batch-delete", json={"ids": []}).status_code == 422
    with Session(db.engine) as session:
        expected = {"0", "405", "406", "407", "408"}
        assert set(session.exec(select(db.TaskModel.id))) == expected
        assert set(session.exec(select(db.TaskEventModel.task_id))) == expected


def test_mailbox_purge_preserves_accounts_and_shared_parent(records):
    with db.engine.begin() as conn:
        conn.execute(insert(db.ProviderResourceModel.__table__), [
            dict(account_id=1, provider_name="test", resource_type="mailbox", handle=address)
            for address in ("box_1@example.org", "another@example.org")
        ])
    assert records.get("/mailboxes/resources?page=1&status=any").json()["total"] == 4
    assert records.delete("/mailboxes/resources/mbr_1").json()["deleted"] == 1
    assert records.get("/mailboxes/resources/mbr_1").status_code == 404
    with Session(db.engine) as session:
        assert session.get(db.AccountModel, 1)
        assert session.get(db.MailboxProviderAccountModel, 1)
        assert not session.exec(select(db.MailboxAccountLinkModel)).all()
        assert not session.exec(select(db.MailboxAllocationModel)).all()
        assert session.exec(select(db.ProviderResourceModel.handle)).all() == ["another@example.org"]
    data = records.get("/mailboxes/resources?page=1&status=any&select_all=true").json()
    versions = {row["id"]: row["updated_at"] for row in data["items"]}
    result = records.post("/mailboxes/resources/batch-delete", json={
        "ids": [*versions, "mbr_1", "mbr_2"], "versions": versions,
    }).json()
    assert result == {"deleted": 3, "missing": 1, "protected_ids": []}
    with Session(db.engine) as session:
        assert not session.exec(select(db.MailboxResourceModel)).all()
        assert not session.get(db.MailboxProviderAccountModel, 1)
        assert not session.execute(text("PRAGMA foreign_key_check")).all()


def test_mailbox_delete_rechecks_version_and_active_allocation(records):
    with db.engine.begin() as conn:
        conn.execute(insert(db.MailboxAllocationModel.__table__), dict(
            id="active", resource_id=3, attempt_id="current", status="active",
        ))
    result = records.post("/mailboxes/resources/batch-delete", json={
        "ids": ["mbr_2", "mbr_3"], "versions": {"mbr_2": "old"},
    }).json()
    assert result == {"deleted": 0, "protected_ids": ["mbr_2", "mbr_3"], "missing": 0}
    assert records.delete("/mailboxes/resources/mbr_3").status_code == 409
    assert records.post("/mailboxes/resources/batch-delete", json={"ids": []}).status_code == 422


def test_mailbox_delete_addresses_deduplicated_legacy_rows(records):
    mailbox_store.MAILBOX_ACCOUNTS_FILE.write_text(json.dumps([{"id": "old", "provider": "test"}]))
    mailbox_store.MAILBOX_ADDRESSES_FILE.write_text(json.dumps([
        {"id": "alias", "mailbox_account_id": "old", "address": "alias@example.org"},
        {"id": "keep", "mailbox_account_id": "old", "address": "another@example.org"},
        {"id": "duplicate", "mailbox_account_id": "old", "address": "BOX_1@example.org"},
    ]))
    mailbox_store.ACCOUNT_MAILBOX_LINKS_FILE.write_text(json.dumps([{"mailbox_address_id": "alias"}]))
    data = records.post("/mailboxes/resources/batch-delete", json={"ids": ["alias", "mbr_1"]}).json()
    assert data["deleted"] == 2
    store = mailbox_store.MailboxStore()
    assert [row["id"] for row in store.list_addresses()] == ["keep"]
    assert store.list_accounts() and not store.list_links()
    assert records.get("/mailboxes/resources?page=1&status=any").json()["total"] == 4


def test_mailbox_file_failure_rolls_back_database_and_links(records, monkeypatch):
    mailbox_store.MAILBOX_ACCOUNTS_FILE.write_text(json.dumps([{"id": "old", "provider": "test"}]))
    mailbox_store.MAILBOX_ADDRESSES_FILE.write_text(json.dumps([
        {"id": "alias", "mailbox_account_id": "old", "address": "alias@example.org"},
    ]))
    links = [{"mailbox_address_id": "alias"}]
    mailbox_store.ACCOUNT_MAILBOX_LINKS_FILE.write_text(json.dumps(links))
    write = mailbox_store._write_list

    def fail(path, rows):
        if path == mailbox_store.MAILBOX_ADDRESSES_FILE:
            raise OSError("simulated write failure")
        write(path, rows)

    monkeypatch.setattr(mailbox_store, "_write_list", fail)
    result = records.post("/mailboxes/resources/batch-delete", json={"ids": ["alias", "mbr_1"]})
    assert result.status_code == 409
    assert mailbox_store.MailboxStore().list_links() == links
    with Session(db.engine) as session:
        assert session.get(db.MailboxResourceModel, 1)
        assert session.exec(select(db.MailboxAccountLinkModel.account_id)).one() == 1
        assert len(session.exec(select(db.MailboxAllocationModel)).all()) == 2


@pytest.mark.parametrize("orphan", [False, True])
def test_full_history_delete_never_removes_unrelated_events(records, orphan):
    ids = [str(i) for i in range(401)]
    with db.engine.begin() as conn:
        conn.execute(insert(db.TaskModel.__table__), [
            dict(id=key, type="example", status="succeeded") for key in ids
        ])
        conn.execute(insert(db.TaskEventModel.__table__), [
            dict(task_id=key) for key in ids + (["unrelated"] if orphan else [])
        ])
    result = records.post("/tasks/batch-delete", json={"ids": [*ids, "0", "missing"]}).json()
    assert result["deleted"] == len(ids) and result["missing"] == 1
    with Session(db.engine) as session:
        assert not session.exec(select(db.TaskModel)).all()
        assert session.exec(select(db.TaskEventModel.task_id)).all() == (["unrelated"] if orphan else [])
