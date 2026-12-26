from __future__ import annotations

import json

import pytest

from core.api_mailbox import ApiMailboxPool, parse_api_mailbox_json, parse_api_mailbox_rows
from core.mailbox_lifecycle import ALLOCATION_FAILED, MailboxAllocationLifecycle


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
        self.status_code = 200
        self.text = payload if isinstance(payload, str) else json.dumps(payload)

    def json(self):
        if isinstance(self.payload, str):
            raise ValueError("not json")
        return self.payload

    def raise_for_status(self):
        return None


class FakeSession:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        payload = self.payloads.pop(0) if len(self.payloads) > 1 else self.payloads[0]
        return FakeResponse(payload)


def test_parse_api_mailbox_rows_accepts_email_and_full_api_url():
    rows = parse_api_mailbox_rows(
        "user+tag@outlook.com----https://mail.example/api/code?email=user%2Btag%40outlook.com&pass=secret&json=1"
    )

    assert len(rows) == 1
    assert rows[0].email == "user+tag@outlook.com"
    assert rows[0].api_url.endswith("&json=1")


def test_parse_api_mailbox_rows_accepts_flysms_pickup_url():
    rows = parse_api_mailbox_rows(
        "lyses-danish-7c@icloud.com---tok_secret---"
        "https://flysms.xyz/icloud/pickup#email=lyses-danish-7c%40icloud.com&key=tok_secret"
    )

    assert len(rows) == 1
    assert rows[0].email == "lyses-danish-7c@icloud.com"
    assert rows[0].api_url == "https://flysms.xyz/icloud/api/pickup/messages/latest"
    assert rows[0].token == "tok_secret"
    assert rows[0].referer == "https://flysms.xyz/icloud/pickup"
    assert rows[0].provider == "flysms"


def test_parse_api_mailbox_rows_accepts_icsms_pickup_url():
    rows = parse_api_mailbox_rows(
        "user@icloud.com---tok_secret---"
        "https://icsms.top/pickup#email=user%40icloud.com&key=tok_secret"
    )

    assert len(rows) == 1
    assert rows[0].api_url == "https://icsms.top/api/pickup/messages/latest"
    assert rows[0].token == "tok_secret"
    assert rows[0].referer == "https://icsms.top/pickup"
    assert rows[0].provider == "icsms"


def test_api_mailbox_rejects_token_format_for_unknown_provider():
    try:
        parse_api_mailbox_rows("user@example.com---tok_secret---https://mail.example/pickup")
    except ValueError as exc:
        assert "仅支持 flysms.xyz/flysms.top/icsms.top" in str(exc)
    else:
        raise AssertionError("unknown token mailbox row should fail")


def test_api_mailbox_rejects_invalid_row_format():
    try:
        parse_api_mailbox_rows("user@example.com")
    except ValueError as exc:
        assert "邮箱----完整 API URL" in str(exc)
    else:
        raise AssertionError("invalid API mailbox row should fail")


def test_parse_api_mailbox_json_accepts_string_array_and_object_entries():
    rows = parse_api_mailbox_json(
        {
            "mailboxes": [
                "first@example.com----https://mail.example/first",
                {"email": "second@example.com", "api_url": "https://mail.example/second"},
                {
                    "email": "third@icloud.com",
                    "token": "tok_secret",
                    "pickup_url": "https://icsms.top/pickup#email=third%40icloud.com&key=tok_secret",
                },
            ]
        }
    )

    assert [row.email for row in rows] == [
        "first@example.com",
        "second@example.com",
        "third@icloud.com",
    ]
    assert rows[2].provider == "icsms"
    assert rows[2].token == "tok_secret"


def test_api_mailbox_loads_json_file_and_merges_with_text(tmp_path):
    pool_file = tmp_path / "mailboxes.json"
    pool_file.write_text(
        json.dumps(
            [
                {"email": "duplicate@example.com", "api_url": "https://file.example/duplicate"},
                {"email": "file@example.com", "api_url": "https://file.example/code"},
            ]
        ),
        encoding="utf-8",
    )
    mailbox = ApiMailboxPool(
        pool_text="duplicate@example.com----https://text.example/duplicate",
        pool_file=str(pool_file),
    )

    rows = mailbox._entries()

    assert [row.email for row in rows] == ["duplicate@example.com", "file@example.com"]
    assert rows[0].api_url == "https://text.example/duplicate"


def test_api_mailbox_loads_line_based_pool_file(tmp_path):
    pool_file = tmp_path / "email.json"
    pool_file.write_text(
        "# one mailbox per line\n"
        "first@example.com---tok_first---https://icsms.top/pickup#email=first%40example.com&key=tok_first\n"
        "second@example.com----https://mail.example/second\n",
        encoding="utf-8",
    )

    rows = ApiMailboxPool(pool_file=str(pool_file))._entries()

    assert [row.email for row in rows] == ["first@example.com", "second@example.com"]
    assert rows[0].provider == "icsms"
    assert rows[1].api_url == "https://mail.example/second"


def test_api_mailbox_rereads_json_file_without_recreating_pool(tmp_path):
    pool_file = tmp_path / "mailboxes.json"
    pool_file.write_text(
        json.dumps([{"email": "first@example.com", "api_url": "https://mail.example/first"}]),
        encoding="utf-8",
    )
    mailbox = ApiMailboxPool(pool_file=str(pool_file))
    assert mailbox._entries()[0].email == "first@example.com"

    pool_file.write_text(
        json.dumps([{"email": "second@example.com", "api_url": "https://mail.example/second"}]),
        encoding="utf-8",
    )

    assert mailbox._entries()[0].email == "second@example.com"


def test_api_mailbox_reports_invalid_json_file_location(tmp_path):
    pool_file = tmp_path / "mailboxes.json"
    pool_file.write_text('{"mailboxes": [', encoding="utf-8")
    mailbox = ApiMailboxPool(pool_file=str(pool_file))

    try:
        mailbox._entries()
    except RuntimeError as exc:
        message = str(exc)
        assert "JSON 格式错误" in message
        assert "第 1 行" in message
    else:
        raise AssertionError("invalid JSON should fail")


def test_api_mailbox_ignores_baseline_code_and_returns_new_code(tmp_path):
    session = FakeSession([
        {"data": {"verification_code": "111111"}},
        {"data": {"verification_code": "111111"}},
        {"data": {"verification_code": "654321"}},
    ])
    mailbox = ApiMailboxPool(
        pool_text="user@example.com----https://mail.example/api/code?token=secret",
        state_file=str(tmp_path / "state.json"),
        poll_interval=0,
        session=session,
    )
    account = mailbox.get_email()
    before_ids = mailbox.get_current_ids(account)

    code = mailbox.wait_for_code(account, timeout=1, before_ids=before_ids)

    assert code == "654321"
    assert session.calls[0][0] == "https://mail.example/api/code?token=secret"


def test_api_mailbox_settle_waits_for_latest_code(tmp_path):
    session = FakeSession([
        {"data": {"verification_code": "222222"}},
        {"data": {"verification_code": "333333"}},
    ])
    mailbox = ApiMailboxPool(
        pool_text="user@example.com----https://mail.example/api/code?token=secret",
        state_file=str(tmp_path / "state.json"),
        poll_interval=0.01,
        otp_settle_seconds=0.05,
        session=session,
    )
    account = mailbox.get_email()

    code = mailbox.wait_for_code(account, timeout=1)

    assert code == "333333"
    assert len(session.calls) >= 3


def test_api_mailbox_extracts_labelled_plain_text_without_using_email_digits(tmp_path):
    session = FakeSession([
        "email=user927958@example.com; verification code: 482615",
    ])
    mailbox = ApiMailboxPool(
        pool_text="user927958@example.com----https://mail.example/code",
        state_file=str(tmp_path / "state.json"),
        allow_reuse=True,
        poll_interval=0,
        session=session,
    )
    account = mailbox.get_email()

    assert mailbox.wait_for_code(account, timeout=1) == "482615"


def test_api_mailbox_reads_flysms_latest_message_with_auth_headers(tmp_path):
    session = FakeSession([
        {
            "email": "lyses-danish-7c@icloud.com",
            "message": {
                "mailbox": "INBOX",
                "uid": 4295005876,
                "subject": "Your temporary ChatGPT verification code",
                "from": "ChatGPT <noreply@tm.openai.com>",
                "to": "lyses-danish-7c@icloud.com",
                "date": "2026-07-28T10:31:06.000Z",
                "text": "Enter this temporary verification code to continue: 488272 Please ignore this email.",
                "html": "<!doctype html><html><body>488272</body></html>",
            },
        }
    ])
    mailbox = ApiMailboxPool(
        pool_text=(
            "lyses-danish-7c@icloud.com---tok_secret---"
            "https://flysms.top/icloud/pickup#email=lyses-danish-7c%40icloud.com&key=tok_secret"
        ),
        state_file=str(tmp_path / "state.json"),
        poll_interval=0,
        session=session,
    )
    account = mailbox.get_email()

    assert mailbox.wait_for_code(account, timeout=1) == "488272"
    url, kwargs = session.calls[0]
    headers = kwargs["headers"]
    assert url == "https://flysms.top/icloud/api/pickup/messages/latest"
    assert headers["Authorization"] == "Bearer tok_secret"
    assert headers["X-Mailbox-Email"] == "lyses-danish-7c@icloud.com"
    assert headers["Referer"] == "https://flysms.top/icloud/pickup"


def test_api_mailbox_reads_icsms_latest_message_with_auth_headers(tmp_path):
    session = FakeSession([{"message": {"text": "verification code: 384921"}}])
    mailbox = ApiMailboxPool(
        pool_text=(
            "user@icloud.com---tok_secret---"
            "https://icsms.top/pickup#email=user%40icloud.com&key=tok_secret"
        ),
        state_file=str(tmp_path / "state.json"),
        poll_interval=0,
        session=session,
    )
    account = mailbox.get_email()

    assert mailbox.wait_for_code(account, timeout=1) == "384921"
    url, kwargs = session.calls[0]
    headers = kwargs["headers"]
    assert url == "https://icsms.top/api/pickup/messages/latest"
    assert headers["Authorization"] == "Bearer tok_secret"
    assert headers["X-Mailbox-Email"] == "user@icloud.com"
    assert headers["Referer"] == "https://icsms.top/pickup"


def test_api_mailbox_account_metadata_keeps_runtime_api_url(tmp_path):
    api_url = "https://mail.example/api/code?token=secret"
    mailbox = ApiMailboxPool(
        pool_text=f"user@example.com----{api_url}",
        state_file=str(tmp_path / "state.json"),
    )

    account = mailbox.get_email()

    assert account.extra["provider_account"]["provider_name"] == "api_mailbox"
    assert account.extra["provider_account"]["credentials"]["api_url"] == api_url


def test_api_mailbox_account_metadata_keeps_flysms_runtime_credentials(tmp_path):
    mailbox = ApiMailboxPool(
        pool_text="user@icloud.com---tok_secret---https://flysms.xyz/icloud/pickup#email=user%40icloud.com&key=tok_secret",
        state_file=str(tmp_path / "state.json"),
    )

    account = mailbox.get_email()
    credentials = account.extra["provider_account"]["credentials"]

    assert credentials["api_url"] == "https://flysms.xyz/icloud/api/pickup/messages/latest"
    assert credentials["token"] == "tok_secret"
    assert credentials["referer"] == "https://flysms.xyz/icloud/pickup"
    assert credentials["provider"] == "flysms"


def test_api_mailbox_legacy_used_ledger_no_longer_decides_availability(tmp_path):
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps({"used": {"user@example.com": {"email": "user@example.com"}}}),
        encoding="utf-8",
    )
    mailbox = ApiMailboxPool(
        pool_text="user@example.com----https://mail.example/code",
        state_file=str(state_file),
    )

    assert mailbox.get_email().email == "user@example.com"
    assert json.loads(state_file.read_text(encoding="utf-8"))["used"]


def test_api_mailbox_detects_revoked_mailbox_payload():
    class RevokedSession:
        def __init__(self):
            self.calls = 0

        def get(self, *_args, **_kwargs):
            self.calls += 1
            response = FakeResponse(
                {
                    "code": "invalid_access",
                    "message": "邮箱不存在或已撤销",
                    "retryable": False,
                    "success": False,
                }
            )
            response.status_code = 200
            return response

    session = RevokedSession()
    mailbox = ApiMailboxPool(
        pool_text="revoked@example.com----https://mail.example/code",
        session=session,
    )
    account = mailbox.get_email()

    with pytest.raises(RuntimeError, match="API 邮箱不可用") as exc_info:
        mailbox.get_current_ids(account)
    assert getattr(exc_info.value, "mailbox_invalid", False) is True

    with pytest.raises(RuntimeError, match="API 邮箱不可用"):
        mailbox.wait_for_code(account, timeout=1, before_ids=set())


def test_api_mailbox_does_not_allocate_plus_alias_of_allocated_parent():
    lifecycle = MailboxAllocationLifecycle()
    parent_row = "parent@example.com----https://mail.example/code"
    alias_row = "parent+alias@example.com----https://mail.example/alias"
    other_row = "other@example.com----https://mail.example/other"
    lifecycle.allocate(
        mailbox_account=ApiMailboxPool(pool_text=parent_row).get_email(),
        provider="api_mailbox",
        platform="chatgpt",
        attempt_id="parent-held",
    )
    pool = ApiMailboxPool(pool_text="\n".join([parent_row, alias_row, other_row]))

    assert pool.peek_email() == "other@example.com"

    only_related = ApiMailboxPool(pool_text="\n".join([parent_row, alias_row]))
    with pytest.raises(RuntimeError, match="当前可分配 0"):
        only_related.get_email()


def test_resource_page_and_allocator_use_the_same_api_pool_availability(client, tmp_path):
    lifecycle = MailboxAllocationLifecycle()
    held_row = "held@example.com----https://mail.example/code?key=private-key"
    other_row = "removed@example.com----https://mail.example/other"
    lifecycle.allocate(
        mailbox_account=ApiMailboxPool(pool_text=held_row).get_email(),
        provider="api_mailbox", platform="chatgpt", attempt_id="held",
    )
    released = lifecycle.allocate(
        mailbox_account=ApiMailboxPool(pool_text=other_row).get_email(),
        provider="api_mailbox", platform="chatgpt", attempt_id="released",
    )
    lifecycle.release(released.id, outcome=ALLOCATION_FAILED)

    pool_file = tmp_path / "pool.json"
    fresh_row = "new@example.com----https://mail.example/fresh"
    pool_file.write_text(json.dumps([held_row, fresh_row]), encoding="utf-8")
    setting = client.put("/api/provider-settings", json={
        "provider_type": "mailbox", "provider_key": "api_mailbox",
        "config": {"api_mailbox_pool_text": held_row, "api_mailbox_pool_file": str(pool_file)},
    })
    assert setting.status_code == 200

    response = client.get("/api/mailboxes/resources", params={"summary": True})
    assert response.status_code == 200
    assert "private-key" not in response.text
    data = response.json()
    rows = {item["address"]: item for item in data["items"]}
    assert rows["removed@example.com"]["status"] == "available"
    assert rows["removed@example.com"]["in_api_pool"] is False
    assert rows["held@example.com"]["in_api_pool"] is True
    assert "new@example.com" not in rows
    assert data["api_mailbox_pool"] == {"total": 2, "allocatable": 1}
    allocator = ApiMailboxPool(pool_text=held_row, pool_file=str(pool_file))
    assert allocator.peek_email() == "new@example.com"

    pool_file.write_text(json.dumps([held_row]), encoding="utf-8")
    data = client.get("/api/mailboxes/resources", params={"summary": True}).json()
    assert data["api_mailbox_pool"] == {"total": 1, "allocatable": 0}
    with pytest.raises(RuntimeError, match="池条目 1，当前可分配 0"):
        allocator.get_email()

    pool_file.write_text("{ invalid", encoding="utf-8")
    data = client.get("/api/mailboxes/resources", params={"summary": True}).json()
    assert "error" in data["api_mailbox_pool"]
    assert all("in_api_pool" not in item for item in data["items"])
