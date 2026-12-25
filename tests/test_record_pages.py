"""Local record maintenance only. Never start background workers here."""
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, insert, inspect, text
from sqlmodel import Session, select

from api import accounts, mailboxes, tasks
from application.tasks import append_task_event
from core import api_mailbox, db, mailbox_store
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


@pytest.fixture()
def configured_pool(records, monkeypatch, tmp_path):
    monkeypatch.setattr(api_mailbox, "PROJECT_ROOT", tmp_path)
    pool = tmp_path / "data" / "email.json"
    pool.parent.mkdir()
    with db.engine.begin() as conn:
        conn.execute(insert(db.ProviderSettingModel.__table__), dict(
            provider_type="mailbox", provider_key="api_mailbox",
            config_json=json.dumps({"api_mailbox_pool_file": "data/email.json"}),
        ))
    return pool


def test_purge_removes_matching_pool_lines_and_handles_write_failure(records, configured_pool, monkeypatch):
    pool = configured_pool
    pool.write_text(
        "# keep this comment\n"
        "box_3@example.org---token---https://icsms.top/pickup#email=box_3%40example.org\n"
        "keep@example.org----https://mail.example/keep\n"
        "unused@example.org----https://mail.example/unused\n",
        encoding="utf8",
    )
    result = records.delete("/mailboxes/resources/mbr_3")
    assert result.status_code == 200
    assert "box_3@example.org" not in pool.read_text(encoding="utf8")
    assert "keep@example.org" in pool.read_text(encoding="utf8")

    # The JSON form removes one complete object and keeps other properties.
    with db.engine.begin() as conn:
        conn.execute(insert(db.MailboxResourceModel.__table__), dict(
            id=5, provider_account_id=1, provider_name="api_mailbox",
            resource_identifier="5", address="box_5@example.org", status="available",
        ))
    pool.write_text(json.dumps([
        {"email": "box_5@example.org", "api_url": "https://mail.example/five"},
        {"email": "keep@example.org", "api_url": "https://mail.example/keep"},
    ], ensure_ascii=False), encoding="utf8")
    result = records.delete("/mailboxes/resources/mbr_5")
    assert result.status_code == 200
    assert [item["email"] for item in json.loads(pool.read_text(encoding="utf8"))] == ["keep@example.org"]

    # A pool file failure prevents the database resource deletion.
    with db.engine.begin() as conn:
        conn.execute(insert(db.MailboxResourceModel.__table__), dict(
            id=6, provider_account_id=1, provider_name="api_mailbox",
            resource_identifier="6", address="box_6@example.org", status="available",
        ))
    pool.write_text("box_6@example.org----https://mail.example/six\n", encoding="utf8")
    monkeypatch.setattr(
        mailbox_store.MailboxStore,
        "_write_pool_file",
        staticmethod(lambda *args: (_ for _ in ()).throw(OSError("pool write failed"))),
    )
    response = records.delete("/mailboxes/resources/mbr_6")
    assert response.status_code == 409
    assert records.get("/mailboxes/resources/mbr_6").status_code == 200


def test_batch_purge_removes_exact_duplicates_and_legacy_rows_only(records, configured_pool):
    mailbox_store.MAILBOX_ACCOUNTS_FILE.write_text(json.dumps([{"id": "old", "provider": "api_mailbox"}]))
    mailbox_store.MAILBOX_ADDRESSES_FILE.write_text(json.dumps([
        {"id": "legacy", "mailbox_account_id": "old", "address": "old@example.org"},
    ]))
    header = b"\xef\xbb\xbf# box_3@example.org\r\n"
    keep = (b"otherbox_3@example.org----https://example.org/keep?value=box_3@example.org\r\n"
            b"box_1@example.org----https://example.org/other-provider\n")
    configured_pool.write_bytes(header + b" Box_3@EXAMPLE.ORG ----https://example.org/one\r\n" + keep +
                                 b"old@example.org----https://example.org/old\n"
                                 b"box_3@example.org----https://example.org/two")
    response = records.post("/mailboxes/resources/batch-delete", json={"ids": ["mbr_1", "mbr_3", "legacy"]})
    assert response.json()["deleted"] == 3
    assert configured_pool.read_bytes() == header + keep


def test_purge_restores_pool_if_commit_fails(records, configured_pool):
    original = b"\xef\xbb\xbfbox_3@example.org----https://example.org/test\r\n"
    configured_pool.write_bytes(original)

    def fail_commit(connection):
        assert configured_pool.read_bytes() == b"\xef\xbb\xbf"
        raise OSError("simulated commit failure")

    event.listen(db.engine, "commit", fail_commit)
    try:
        assert records.delete("/mailboxes/resources/mbr_3").status_code == 409
    finally:
        event.remove(db.engine, "commit", fail_commit)
    assert configured_pool.read_bytes() == original
    assert records.get("/mailboxes/resources/mbr_3").status_code == 200


def test_protected_and_malformed_pool_are_preserved(records, configured_pool):
    original = b'{"mailboxes": [{"email":"box_3@example.org"}], "keep": 42}'
    configured_pool.write_bytes(original)
    response = records.post("/mailboxes/resources/batch-delete", json={
        "ids": ["mbr_3"], "versions": {"mbr_3": "stale"},
    })
    assert response.json()["protected_ids"] == ["mbr_3"]
    assert configured_pool.read_bytes() == original
    configured_pool.write_bytes(b'{"mailboxes": [')
    assert records.delete("/mailboxes/resources/mbr_3").status_code == 409
    assert configured_pool.read_bytes() == b'{"mailboxes": ['
    configured_pool.write_bytes(original)
    assert records.delete("/mailboxes/resources/mbr_3").status_code == 200
    assert json.loads(configured_pool.read_bytes()) == {"mailboxes": [], "keep": 42}


def test_last_pool_row_can_be_deleted_without_invalidating_inventory(records, configured_pool):
    configured_pool.write_bytes(b"box_3@example.org----https://example.org/test\n")
    assert records.delete("/mailboxes/resources/mbr_3").status_code == 200
    assert configured_pool.read_bytes() == b""
    result = records.get("/mailboxes/resources?page=1").json()
    assert result["api_mailbox_pool"] == {"total": 0, "allocatable": 0}


def test_resource_page_filters_review_category_and_includes_dead_archived(records):
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE mailbox_resources SET metadata_json = :m WHERE id = 4"), {
            "m": json.dumps({
                "review_category": "consumed_login", "failure_code": "invalid_auth_step",
                "failure_stage": "password", "recoverable": True, "recover_action": "login",
                "review_reason": "invalid_auth_step",
            }),
        })
        conn.execute(text("UPDATE mailbox_resources SET metadata_json = :m WHERE id = 2"), {
            "m": json.dumps({
                "review_category": "dead", "failure_code": "revoked",
                "recoverable": False, "recover_action": "none",
                "review_reason": "API 邮箱不可用: invalid_access",
            }),
        })
    data = records.get(
        "/mailboxes/resources?summary=true&page=1&status=all&category=consumed_login"
    ).json()
    assert data["total"] == 1
    assert data["items"][0]["address"] == "box_4@example.org"
    assert data["items"][0]["review_category"] == "consumed_login"
    assert data["items"][0]["failure_code"] == "invalid_auth_step"
    assert data["review_counts"] == {"consumed_login": 1, "dead": 1}

    dead = records.get(
        "/mailboxes/resources?summary=true&page=1&status=all&category=dead"
    ).json()
    assert dead["total"] == 1
    assert dead["items"][0]["address"] == "box_2@example.org"
    assert dead["items"][0]["status"] == "archived"
    assert dead["items"][0]["review_category"] == "dead"

    unfiltered = records.get("/mailboxes/resources?summary=true&page=1&status=all").json()
    assert "box_2@example.org" not in [item["address"] for item in unfiltered["items"]]


def test_validate_dead_endpoint_archives_revoked_mailbox(records, monkeypatch):
    class FakeEntry:
        email = "box_3@example.org"
        key = "3"

    class FakePool:
        def _entries(self):
            return [FakeEntry()]

        def inventory(self):
            return [FakeEntry()], [FakeEntry()]

        def _request(self, entry):
            error = RuntimeError("API 邮箱不可用: mailbox_invalid: invalid_access")
            error.mailbox_invalid = True
            raise error

    monkeypatch.setattr(
        mailboxes.ApiMailboxPool,
        "from_config",
        classmethod(lambda cls, config: FakePool()),
    )
    monkeypatch.setattr(
        mailboxes.ProviderSettingsRepository,
        "resolve_runtime_settings",
        lambda self, *args, **kwargs: {},
    )
    resource_id = MailboxAllocationLifecycle.public_resource_id(3)
    response = records.post("/mailboxes/resources/validate-dead", json={"ids": [resource_id]})
    assert response.status_code == 200
    assert response.json() == {
        "checked": 1, "valid": 0, "archived": 1, "skipped": 0, "failed": 0, "errors": [],
    }
    with Session(db.engine) as session:
        resource = session.get(db.MailboxResourceModel, 3)
        assert resource.status == "archived"
        metadata = resource.get_metadata()
        assert metadata["review_category"] == "dead"
        assert metadata["failure_code"] == "revoked"
    dead = records.get(
        "/mailboxes/resources?summary=true&page=1&status=all&category=dead"
    ).json()
    assert [item["address"] for item in dead["items"]] == ["box_3@example.org"]
