"""Email is sent in a worker thread with a timeout: smtplib blocks, and the event loop
is shared with the deployment worker."""

import asyncio
import threading

import notifications


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.timeout = host, port, timeout
        self.thread = threading.get_ident()
        self.sent = []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, msg):
        self.sent.append(msg)


def test_email_is_sent_off_the_event_loop_with_a_timeout(monkeypatch):
    FakeSMTP.instances = []
    monkeypatch.setattr(notifications.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(notifications, "SMTP_TIMEOUT_SECONDS", 7.5)
    client = notifications.EmailNotificationClient("mail", 587, "u", "p", "dp@example.org", ["ops@example.org"])

    async def send():
        return threading.get_ident(), await client._send_impl({"type": "change_approved", "change_id": "CHG-1"})

    loop_thread, ok = asyncio.run(send())
    assert ok is True
    smtp = FakeSMTP.instances[0]
    assert smtp.timeout == 7.5 and smtp.sent
    assert smtp.thread != loop_thread
