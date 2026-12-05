"""IMAP access.

`imap-tools` is synchronous and IMAP connections go stale when idle, so every
operation opens its own short-lived connection inside a worker thread. That
costs a login per call and buys not having to nurse a long-lived socket back
to life mid-request.
"""

from __future__ import annotations

import imaplib
import logging
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable

import anyio
from imap_tools import AND, MailBox, MailMessageFlags
from imap_tools.errors import MailboxLoginError, UnexpectedCommandStatusError
from imap_tools.utils import quote

from .bodystructure import attachments_by_uid
from .settings import Settings
from .tls import client_context

logger = logging.getLogger(__name__)


def _charset(criteria: Any) -> str:
    """IMAP search strings are 8-bit text: anything beyond ASCII needs CHARSET UTF-8,
    otherwise imap-tools fails with "'ascii' codec can't encode character"."""
    return "US-ASCII" if str(criteria).isascii() else "UTF-8"


class MailError(RuntimeError):
    """A failure that is safe to show to a caller and to write to a log.

    The text is always ours. imap-tools and imaplib put the server's raw answer into their
    exception text, which can carry personal data, so `imap_failure` turns them into a stable
    `code` and a generic sentence, and `source` keeps only the name of the original class.
    """

    def __init__(self, message: str, *, code: str = "mail_error", source: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.source = source


def imap_failure(exc: BaseException) -> MailError:
    """The public form of an IMAP failure: a stable code and generic text, never the raw text."""
    if isinstance(exc, MailboxLoginError):
        code, text = "imap_login_failed", "The mail server refused the login."
    elif isinstance(exc, UnexpectedCommandStatusError):
        code, text = "imap_command_failed", "The mail server refused the request."
    elif isinstance(exc, imaplib.IMAP4.abort):
        code, text = "imap_connection_lost", "The connection to the mail server was lost."
    elif isinstance(exc, imaplib.IMAP4.error):
        code, text = "imap_command_failed", "The mail server refused the request."
    elif isinstance(exc, OSError):  # sockets, TLS, timeouts
        code, text = "imap_unreachable", "Could not reach the mail server."
    elif isinstance(exc, (TypeError, ValueError)):  # e.g. a uid the library refuses to use
        code, text = "imap_invalid_request", "The mail library did not accept a value in the request."
    else:
        code, text = "imap_error", "The mail operation failed."
    return MailError(f"{text} ({code})", code=code, source=type(exc).__name__)


class UnsafeInput(MailError):
    """A caller-supplied string that must never reach the IMAP connection."""


def reject_control_chars(**values: str | None) -> None:
    """Refuse any string that holds a control character (CR, LF, NUL, ESC, DEL, C1 ...).

    imaplib joins command arguments with spaces and writes `tag NAME args CRLF` without looking
    inside them, so a CR or LF in a search string is a command boundary: the rest of the string
    runs as another IMAP command with the mailbox's credentials, past the delete switch and the
    confirm gate. The input is refused as it is, never stripped or normalised into something
    valid, and this runs before a connection is opened. Ordinary text, diacritics included,
    passes.
    """
    for name, value in values.items():
        if value is not None and any(unicodedata.category(ch) == "Cc" for ch in value):
            raise UnsafeInput(
                f"Refused: {name} contains a control character (CR, LF, NUL or similar). "
                "Nothing was sent to the mailbox."
            )


@dataclass(frozen=True)
class RawMessage:
    """A message exactly as IMAP returned it. raw is None if it is over the size limit."""

    uid: str
    raw: bytes | None
    flags: frozenset[str]
    internaldate: float | None


def parse_fetch_response(data: list) -> tuple[bytes, bytes | None]:
    """Split an imaplib FETCH response into its metadata and the one literal.

    Metadata can arrive before or after the literal. It is never searched for in the
    literal itself, because that part was written by whoever sent the message.
    """
    meta: list[bytes] = []
    literals: list[bytes] = []
    for item in data:
        if isinstance(item, tuple):
            meta.append(item[0])
            literals.append(item[1])
        elif item:
            meta.append(item)
    if len(literals) > 1:
        raise MailError("Unexpected FETCH response.")
    return b" ".join(meta), literals[0] if literals else None


def parse_flags(meta: bytes) -> frozenset[str]:
    match = re.search(rb"FLAGS \(([^)]*)\)", meta)
    if match is None:
        raise MailError("FETCH response has no flags.")
    return frozenset(flag.decode("ascii", "replace") for flag in match.group(1).split())


def parse_internaldate(meta: bytes) -> float | None:
    match = re.search(rb'INTERNALDATE "([^"]+)"', meta)
    if match is None:
        return None
    try:
        # 09-Nov-2026 10:00:00 +0000, and email.utils reads month names without a locale.
        text = match.group(1).decode("ascii").strip().replace("-", " ", 2)
        return parsedate_to_datetime(text).timestamp()
    except (ValueError, TypeError):
        return None


def _hang_up(mailbox: MailBox | None) -> None:
    """Close the socket whatever happened. A failed login or logout never reaches `with` cleanup."""
    if mailbox is None:
        return
    try:
        mailbox.client.shutdown()
    except Exception:  # already closed, or the peer is gone: nothing left to release
        pass


class ImapClient:
    def __init__(self, settings: Settings) -> None:
        self._s = settings

    def _run(
        self, fn: Callable[[MailBox], Any], folder: str | None = "INBOX", timeout: float | None = None
    ) -> Any:
        """Open, log in, run fn, log out. folder=None skips SELECT; timeout bounds connect and every read."""
        failure: MailError
        mailbox: MailBox | None = None
        try:
            options: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
            mailbox = MailBox(
                self._s.imap_host, port=self._s.imap_port, ssl_context=client_context(), **options
            )
            with mailbox.login(self._s.imap_user, self._s.imap_pass, initial_folder=folder):
                return fn(mailbox)
        except MailError:
            raise  # ours already: its text was written here, not by a server
        except Exception as exc:
            failure = imap_failure(exc)
            logger.warning("IMAP operation failed (%s)", failure.source)
        finally:
            _hang_up(mailbox)
        # Raised here, outside the except block, on purpose: the raw exception is neither the
        # cause nor the context, so no traceback printer further up can show what the server said.
        raise failure

    async def run(
        self, fn: Callable[[MailBox], Any], folder: str | None = "INBOX", timeout: float | None = None
    ) -> Any:
        return await anyio.to_thread.run_sync(lambda: self._run(fn, folder, timeout))

    # ---------- reads ----------

    async def folders(self) -> list[dict]:
        def op(mb: MailBox) -> list[dict]:
            out = []
            for info in mb.folder.list():
                try:
                    status = mb.folder.status(info.name, ["MESSAGES", "UNSEEN"])
                except Exception:  # some servers refuse STATUS on \Noselect
                    status = {}
                out.append(
                    {
                        "name": info.name,
                        "messages": status.get("MESSAGES"),
                        "unread": status.get("UNSEEN"),
                    }
                )
            return out

        return await self.run(op)

    @staticmethod
    def _criteria(
        unread_only: bool, sender: str | None, since: str | None, subject: str | None
    ):
        terms: dict[str, Any] = {}
        if unread_only:
            terms["seen"] = False
        if sender:
            terms["from_"] = sender
        if subject:
            terms["subject"] = subject
        if since:
            from datetime import date

            terms["date_gte"] = date.fromisoformat(since)
        return AND(**terms) if terms else "ALL"

    async def list_messages(
        self,
        folder: str,
        limit: int,
        unread_only: bool,
        sender: str | None,
        since: str | None,
        subject: str | None,
    ) -> list:
        reject_control_chars(sender=sender, subject=subject)
        criteria = self._criteria(unread_only, sender, since, subject)

        def op(mb: MailBox) -> list:
            # mark_seen defaults to True in imap-tools; listing a mailbox must
            # never silently mark it read.
            return list(
                mb.fetch(
                    criteria,
                    _charset(criteria),
                    limit=limit,
                    reverse=True,
                    mark_seen=False,
                    headers_only=True,
                    bulk=True,
                )
            )

        return await self.run(op, folder)

    async def get_message(self, folder: str, uid: str, mark_seen: bool) -> Any:
        def op(mb: MailBox):
            found = list(mb.fetch(AND(uid=uid), mark_seen=mark_seen, limit=1))
            if not found:
                raise MailError(f"No message with uid {uid} in {folder}.")
            return found[0]

        return await self.run(op, folder)

    async def search_raw(self, folder: str, criteria: str, limit: int) -> list:
        reject_control_chars(criteria=criteria)

        def op(mb: MailBox) -> list:
            return list(
                mb.fetch(
                    criteria, _charset(criteria), limit=limit, reverse=True,
                    mark_seen=False, headers_only=True, bulk=True,
                )
            )

        return await self.run(op, folder)

    async def delivery_dates(self, folder: str, uids: list[str]) -> dict[str, datetime]:
        """When the server received each message: the fallback date for mail whose own
        Date header is missing. Best effort, an empty answer is fine."""
        if not uids:
            return {}

        def op(mb: MailBox) -> dict[str, datetime]:
            typ, data = mb.client.uid("FETCH", ",".join(uids), "(INTERNALDATE)")
            found: dict[str, datetime] = {}
            for item in data if typ == "OK" else []:
                line = item[0] if isinstance(item, tuple) else item
                if not isinstance(line, bytes):
                    continue
                uid = re.search(rb"UID (\d+)", line)
                stamp = re.search(rb'INTERNALDATE "([^"]+)"', line)
                if uid and stamp:
                    found[uid.group(1).decode()] = parsedate_to_datetime(stamp.group(1).decode())
            return found

        return await self.run(op, folder)

    async def attachment_names(self, folder: str, uids: list[str]) -> dict[str, list[str]]:
        """The attachments of listed messages, from BODYSTRUCTURE: no body is downloaded and
        nothing is marked read. A message the server did not describe is missing."""
        if not uids:
            return {}

        def op(mb: MailBox) -> dict[str, list[str]]:
            typ, data = mb.client.uid("FETCH", ",".join(uids), "(BODYSTRUCTURE)")
            return attachments_by_uid(data) if typ == "OK" else {}

        return await self.run(op, folder)

    async def thread_of(self, folder: str, message_id: str, limit: int) -> list:
        """Best-effort conversation: anything referencing this Message-ID."""
        reject_control_chars(message_id=message_id)
        quoted = quote(message_id)  # one IMAP string, whatever quotes or backslashes it holds

        def op(mb: MailBox) -> list:
            found = list(
                mb.fetch(
                    f'(OR HEADER "In-Reply-To" {quoted} HEADER "References" {quoted})',
                    limit=limit, mark_seen=False, headers_only=True, bulk=True,
                )
            )
            origin = list(
                mb.fetch(f'HEADER "Message-ID" {quoted}',
                         limit=1, mark_seen=False, headers_only=True)
            )
            return origin + found

        return await self.run(op, folder)

    async def approval_candidates(
        self, sender: str, since: date, limit: int, max_bytes: int
    ) -> list[RawMessage]:
        """Newest INBOX messages that may be approvals, as the exact bytes on the server.

        The search only narrows things down. Every result is still verified by the caller,
        so a server or a sender that gets past this filter gains nothing.
        """

        def fetch(mb: MailBox, uid: str, items: str) -> tuple[bytes, bytes | None] | None:
            status, data = mb.client.uid("FETCH", uid, items)
            if status != "OK" or not data or data[0] is None:
                return None
            return parse_fetch_response(data)

        def op(mb: MailBox) -> list[RawMessage]:
            uids = mb.uids(AND(from_=sender, draft=False, date_gte=since))
            newest = sorted(uids, key=int, reverse=True)[:limit]
            found: list[RawMessage] = []
            for uid in newest:
                size = fetch(mb, uid, "(FLAGS INTERNALDATE RFC822.SIZE)")
                if size is None:
                    continue
                measured = re.search(rb"RFC822\.SIZE (\d+)", size[0])
                if measured is None or int(measured.group(1)) > max_bytes:
                    found.append(RawMessage(uid, None, parse_flags(size[0]), parse_internaldate(size[0])))
                    continue
                # BODY.PEEK: an approval check must not mark mail as read.
                full = fetch(mb, uid, "(FLAGS INTERNALDATE BODY.PEEK[])")
                if full is None or full[1] is None:
                    continue
                found.append(RawMessage(uid, full[1], parse_flags(full[0]), parse_internaldate(full[0])))
            return found

        return await self.run(op, "INBOX")

    # ---------- writes ----------

    async def set_seen(self, folder: str, uids: list[str], seen: bool) -> dict:
        def op(mb: MailBox) -> dict:
            mb.flag(uids, MailMessageFlags.SEEN, seen)
            return {"status": "ok", "uids": uids, "seen": seen}

        return await self.run(op, folder)

    async def move(self, folder: str, uids: list[str], destination: str) -> dict:
        def op(mb: MailBox) -> dict:
            if not mb.folder.exists(destination):
                raise MailError(
                    f"Destination folder {destination!r} does not exist. "
                    "List folders first."
                )
            mb.move(uids, destination)
            return {"status": "ok", "uids": uids, "moved_to": destination}

        return await self.run(op, folder)

    async def delete(self, folder: str, uids: list[str]) -> dict:
        def op(mb: MailBox) -> dict:
            mb.delete(uids)  # flags \Deleted and expunges: not recoverable
            return {"status": "ok", "uids": uids, "deleted_from": folder}

        return await self.run(op, folder)

    async def save_sent_copy(self, raw: bytes) -> str:
        """File a copy of a mail that was just sent into SENT_FOLDER. Returns that folder.

        Callers only call this when SENT_FOLDER is set. The folder is never created: a typo,
        or the name a webmail shows instead of the real one ("Odeslané" for "Sent"), would
        otherwise quietly start a second folder. The copy is marked read and dated now.
        """
        folder = self._s.sent_folder

        def op(mb: MailBox) -> str:
            if not mb.folder.exists(folder):
                raise MailError(
                    f"SENT_FOLDER {folder!r} does not exist on the server",
                    code="sent_folder_missing",
                )
            mb.append(raw, folder, flag_set=["\\Seen"])
            return folder

        return await self.run(op)

    async def append_raw(self, folder: str, raw: bytes, flags: list[str]) -> dict:
        def op(mb: MailBox) -> dict:
            if not mb.folder.exists(folder):
                mb.folder.create(folder)
            mb.append(raw, folder, flag_set=flags)
            return {"status": "ok", "folder": folder}

        return await self.run(op, folder)
