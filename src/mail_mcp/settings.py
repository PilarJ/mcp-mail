"""Configuration for one mailbox, loaded from environment / .env.

One process serves exactly one mailbox. Running several mailboxes means
running this image several times with different configuration, which keeps
a compromise of one mailbox from reaching the others.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .external_auth import parse_subjects


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Identity of this instance. ---
    # Shown in the server name, its instructions and every tool description, so
    # a client with several mail connectors can tell them apart.
    mailbox_label: str = Field(alias="MAILBOX_LABEL")

    base_url: str = Field(alias="BASE_URL")

    # --- Inbound auth: who may talk to this MCP server. ---
    github_client_id: str = Field(default="", alias="GITHUB_CLIENT_ID")
    github_client_secret: str = Field(default="", alias="GITHUB_CLIENT_SECRET")
    # proxy: this server runs its own GitHub login (GITHUB_*, ALLOWED_GITHUB_LOGINS).
    # external: tokens come from the authorization server at AUTH_ISSUER, and only
    # ALLOWED_SUBJECTS decides who gets in; the GitHub settings above are ignored.
    auth_mode: Literal["proxy", "external"] = Field(default="proxy", alias="AUTH_MODE")
    auth_issuer: str = Field(default="", alias="AUTH_ISSUER")
    allowed_subjects_raw: str = Field(default="", alias="ALLOWED_SUBJECTS")
    allowed_github_logins_raw: str = Field(default="", alias="ALLOWED_GITHUB_LOGINS")
    jwt_signing_key: str | None = Field(default=None, alias="JWT_SIGNING_KEY")

    # --- IMAP. ---
    imap_host: str = Field(alias="IMAP_HOST")
    imap_port: int = Field(default=993, alias="IMAP_PORT")
    imap_user: str = Field(alias="IMAP_USER")
    imap_pass: str = Field(alias="IMAP_PASS")

    # --- SMTP. ---
    smtp_host: str = Field(alias="SMTP_HOST")
    smtp_port: int = Field(default=465, alias="SMTP_PORT")
    smtp_user: str = Field(alias="SMTP_USER")
    smtp_pass: str = Field(alias="SMTP_PASS")
    from_name: str = Field(default="", alias="FROM_NAME")

    # --- The hard limit on where mail can go. ---
    # Entries are either a full address or "@domain" for everyone at a domain;
    # "*" alone permits any recipient.
    # Empty disables sending entirely: an unset allowlist must fail closed.
    allowed_recipients_raw: str = Field(default="", alias="ALLOWED_RECIPIENTS")

    # Optional guard against an agent sending the same person mail repeatedly.
    # 0 disables it.
    dedup_minutes: int = Field(default=0, alias="DEDUP_MINUTES")

    # Ceiling on how much mail this instance sends, whatever ALLOWED_RECIPIENTS says: every
    # recipient (To and Cc) of every mail sent counts, over a rolling hour and a rolling 24
    # hours, read from the sent-mail audit log. Unset: no ceiling.
    send_max_per_hour: int | None = Field(default=None, ge=1, alias="SEND_MAX_PER_HOUR")
    send_max_per_day: int | None = Field(default=None, ge=1, alias="SEND_MAX_PER_DAY")

    # Folder that receives a copy of every mail sent through this server. Empty:
    # no copy is kept. The folder must exist; it is never created.
    sent_folder: str = Field(default="", alias="SENT_FOLDER")

    # Whether mail_get marks the message read when the call does not say. A call can still
    # pass mark_seen to override it. No other tool ever marks mail read. Empty: the default.
    mark_seen_on_get: bool = Field(default=True, alias="MARK_SEEN_ON_GET")

    # Registers mail_delete, which expunges for good. Off unless asked for.
    allow_delete: bool = Field(default=False, alias="ALLOW_DELETE")

    # Sole approver for sending one specific message outside the allowlist.
    # Unset: mail_request_approval and mail_send_approved are not registered at all.
    approver_address: str = Field(default="", alias="APPROVER_ADDRESS")
    approval_ttl_hours: int = Field(default=72, alias="APPROVAL_TTL_HOURS")
    approval_max_per_hour: int = Field(default=5, alias="APPROVAL_MAX_PER_HOUR")
    approval_max_pending: int = Field(default=10, alias="APPROVAL_MAX_PENDING")

    max_body_chars: int = Field(default=50_000, alias="MAX_BODY_CHARS")
    max_attachment_bytes: int = Field(default=5_000_000, alias="MAX_ATTACHMENT_BYTES")
    # Most text mail_get_attachment returns from one attachment; longer text is cut, and the
    # result says so with truncated and the full length.
    max_attachment_text_chars: int = Field(default=200_000, ge=1, alias="MAX_ATTACHMENT_TEXT_CHARS")

    # Shared secret for GET /health/auth (header X-Health-Token). Unset: the endpoint
    # answers 503 auth_error, it is never open.
    health_token: str | None = Field(default=None, alias="HEALTH_TOKEN")

    data_dir: Path = Field(default=Path("/data"), alias="DATA_DIR")
    host: str = Field(default="0.0.0.0", alias="HOST")
    port: int = Field(default=8000, alias="PORT")

    # --- Error reporting, off unless a DSN and a deployed environment are set. ---
    sentry_dsn: str = Field(default="", alias="SENTRY_DSN")
    sentry_environment: str = Field(default="", alias="SENTRY_ENVIRONMENT")
    sentry_release: str = Field(default="", alias="SENTRY_RELEASE")
    sentry_instance: str = Field(default="", alias="SENTRY_INSTANCE")

    @field_validator("base_url")
    @classmethod
    def _strip_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @model_validator(mode="after")
    def _check_auth_mode(self) -> "Settings":
        if self.auth_mode == "proxy":
            if not (self.github_client_id and self.github_client_secret):
                raise ValueError("GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET are required.")
        else:
            self.auth_issuer = self.auth_issuer.rstrip("/")
            if not self.auth_issuer.startswith("https://"):
                raise ValueError("AUTH_MODE=external needs AUTH_ISSUER, an https URL.")
            _ = self.allowed_subjects  # malformed or empty: stop the start
        return self

    @property
    def allowed_subjects(self) -> frozenset[str]:
        return parse_subjects(self.allowed_subjects_raw)

    @field_validator("send_max_per_hour", "send_max_per_day", "health_token", mode="before")
    @classmethod
    def _empty_is_unset(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("mark_seen_on_get", mode="before")
    @classmethod
    def _empty_is_default(cls, v):
        return True if isinstance(v, str) and not v.strip() else v

    @staticmethod
    def _split(raw: str) -> list[str]:
        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def allowed_github_logins(self) -> list[str]:
        return self._split(self.allowed_github_logins_raw)

    @property
    def allowed_recipients(self) -> list[str]:
        return self._split(self.allowed_recipients_raw)

    @property
    def sent_log_path(self) -> Path:
        return self.data_dir / "sent_log.json"

    @property
    def approval_db_path(self) -> Path:
        return self.data_dir / "approvals.sqlite3"


def load_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
