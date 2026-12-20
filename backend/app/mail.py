"""Outgoing email (docs/EMAIL_RECOVERY_PLAN.md §1).

One small interface, ``Mailer.send``, with three implementations chosen by ``MAIL_PROVIDER``:

- ``resend``: one HTTPS POST to Resend's API with a short timeout and an ``Idempotency-Key``
  per message. The key comes from ``RESEND_API_KEY`` and never reaches a log, an exception
  message or an audit row: failures surface only as an HTTP status and Resend's error type.
- ``console``: development only. Logs the recipient and subject; the body is not logged
  unless ``MAIL_DEV_SHOW_LINKS=1`` is set on a developer machine (codes and links in it).
- ``memory``: tests only. Keeps an outbox in memory.
- ``disabled`` (the default when unset): nothing is sent. Requests that would send mail
  still get their normal, generic answer, so turning mail off reveals nothing.

Staging and production refuse ``console`` and ``memory``, and ``resend`` needs its key, a
sender and an https ``APP_BASE_URL`` that is one of ``TRUSTED_ORIGINS`` (``config_check``).
Links are built only from ``APP_BASE_URL``, never from the request's Host header.
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger("stm.mail")

PROVIDERS = ("disabled", "resend", "console", "memory")
RESEND_URL = "https://api.resend.com/emails"
RESEND_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


@dataclass(frozen=True)
class Message:
    to: str
    subject: str
    text: str
    # 1-256 characters (Resend's limit); the same key never sends twice within 24 hours.
    idempotency_key: str
    html: str | None = None


class MailDeliveryError(Exception):
    """The provider refused or couldn't be reached. ``kind`` is safe to log and audit."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


class Mailer:
    enabled = True

    def send(self, message: Message) -> None:  # pragma: no cover - interface
        raise NotImplementedError


class DisabledMailer(Mailer):
    enabled = False

    def send(self, message: Message) -> None:
        logger.info("Mail is turned off; message not sent", extra={"subject": message.subject})


class ConsoleMailer(Mailer):
    def send(self, message: Message) -> None:
        extra = {"subject": message.subject}
        if os.getenv("MAIL_DEV_SHOW_LINKS") == "1":
            # Bypasses log redaction on purpose so a developer can click the link; never
            # set this anywhere but a developer's own machine.
            print(
                f"\n--- mail to {message.to}: {message.subject}\n{message.text}\n---\n",
                flush=True,
            )
        logger.info("Development mail (not sent)", extra=extra)


@dataclass
class MemoryMailer(Mailer):
    outbox: list[Message] = field(default_factory=list)
    fail_with: str | None = None

    def send(self, message: Message) -> None:
        if self.fail_with:
            raise MailDeliveryError(self.fail_with)
        self.outbox.append(message)


class ResendMailer(Mailer):
    def __init__(
        self, api_key: str, sender: str, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._api_key = api_key
        self._sender = sender
        self._transport = transport

    def __repr__(self) -> str:  # never show the key
        return "ResendMailer()"

    def send(self, message: Message) -> None:
        body: dict[str, object] = {
            "from": self._sender,
            "to": [message.to],
            "subject": message.subject,
            "text": message.text,
        }
        if message.html:
            body["html"] = message.html
        try:
            with httpx.Client(timeout=RESEND_TIMEOUT, transport=self._transport) as client:
                response = client.post(
                    RESEND_URL,
                    json=body,
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Idempotency-Key": message.idempotency_key[:256],
                    },
                )
        except httpx.TimeoutException:
            raise MailDeliveryError("timeout") from None
        except httpx.HTTPError:
            # Drop the original exception: its text can include request details.
            raise MailDeliveryError("network_error") from None
        if response.status_code >= 300:
            kind = "http_error"
            try:
                name = response.json().get("name")
                if isinstance(name, str) and name.replace("_", "").isalnum():
                    kind = name[:60]
            except ValueError:
                pass
            raise MailDeliveryError(f"{response.status_code}:{kind}")


_lock = threading.Lock()
_mailer: Mailer | None = None


def provider_name(env: dict[str, str] | None = None) -> str:
    source = os.environ if env is None else env
    return source.get("MAIL_PROVIDER", "disabled").strip().lower() or "disabled"


def build_mailer() -> Mailer:
    name = provider_name()
    if name == "resend":
        return ResendMailer(os.environ["RESEND_API_KEY"], os.environ["RESEND_FROM_EMAIL"])
    if name == "console":
        return ConsoleMailer()
    if name == "memory":
        return MemoryMailer()
    if name == "disabled":
        return DisabledMailer()
    raise RuntimeError(f"MAIL_PROVIDER must be one of {', '.join(PROVIDERS)}.")


def get_mailer() -> Mailer:
    global _mailer
    with _lock:
        if _mailer is None:
            _mailer = build_mailer()
        return _mailer


def set_mailer(mailer: Mailer | None) -> None:
    """Tests: replace (or with ``None``, reset) the process mailer."""
    global _mailer
    with _lock:
        _mailer = mailer


def app_base_url() -> str:
    """The web app's address for links in mail. Never derived from a request."""
    return os.getenv("APP_BASE_URL", "http://localhost:5173").rstrip("/")
