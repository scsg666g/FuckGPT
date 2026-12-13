from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.base_mailbox import MailboxCodeTimeout
from core.registration.helpers import build_otp_callback
from core.registration.models import RegistrationContext


def test_otp_callback_refreshes_mail_baseline_before_resend():
    class Mailbox:
        def __init__(self):
            self.current_ids_calls = 0
            self.wait_calls = []

        def get_current_ids(self, account):
            self.current_ids_calls += 1
            return {f"message-{self.current_ids_calls}"}

        def wait_for_code(self, account, **kwargs):
            self.wait_calls.append(kwargs)
            return "654321"

    mailbox = Mailbox()
    context = RegistrationContext(
        platform_name="chatgpt",
        platform_display_name="ChatGPT",
        platform=SimpleNamespace(mailbox=mailbox),
        identity=SimpleNamespace(mailbox_account=object(), before_ids={"message-0"}),
        config=SimpleNamespace(),
        email="user@example.com",
        password="Secret123!",
        log_fn=lambda message: None,
    )

    callback = build_otp_callback(context, keyword="verification")

    assert callback is not None
    assert callback() == "654321"
    assert mailbox.wait_calls[-1]["before_ids"] == {"message-0"}

    callback.refresh_before_ids()

    assert callback() == "654321"
    assert mailbox.wait_calls[-1]["before_ids"] == {"message-1"}


def test_registration_records_only_mailbox_code_deadlines_and_clears_on_recovery():
    mailbox = Mock()
    platform = SimpleNamespace(mailbox=mailbox, mailbox_code_timeout="")
    context = SimpleNamespace(platform=platform, identity=SimpleNamespace(mailbox_account=object()), log=lambda _: None)
    callback = build_otp_callback(context)
    mailbox.wait_for_code.side_effect = [TimeoutError("network"), MailboxCodeTimeout("code deadline"), "654321"]
    with pytest.raises(TimeoutError, match="network"):
        callback()
    assert platform.mailbox_code_timeout == ""
    with pytest.raises(MailboxCodeTimeout):
        callback()
    assert platform.mailbox_code_timeout == "code deadline"
    assert callback() == "654321"
    assert platform.mailbox_code_timeout == ""

