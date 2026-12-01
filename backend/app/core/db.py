"""Async SQLAlchemy engine, ORM models and session dependency."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from datetime import datetime, timezone

from sqlalchemy import (JSON, DateTime, ForeignKey, Index, String, Text,
                        UniqueConstraint, event, false, text)
from sqlalchemy.ext.asyncio import (AsyncEngine, AsyncSession,
                                    async_sessionmaker, create_async_engine)
from sqlalchemy.orm import (DeclarativeBase, Mapped, mapped_column,
                            Session as OrmSession, relationship,
                            with_loader_criteria)

from app.core.config import get_settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(dt: datetime) -> datetime:
    """Normalize a DB-loaded datetime to aware UTC.

    Postgres (asyncpg) returns aware datetimes for ``DateTime(timezone=True)``
    columns, but SQLite ignores the timezone flag and returns NAIVE ones —
    so any Python-side comparison of a DB value against :func:`utcnow`
    must go through here or it raises ``TypeError: can't compare offset-naive
    and offset-aware datetimes`` on the SQLite dev/test path.
    """
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class Base(DeclarativeBase):
    pass


class PasswordEntryRecord(Base):
    """One vault entry: a per-user secret stored ENCRYPTED AT REST.

    The ``password_cipher`` column holds a Fernet token (AES-CBC + HMAC,
    random IV per save) — the key lives in the environment/derived from
    the JWT secret, NEVER in this database. Name/login/description stay
    plaintext: they are the searchable metadata, not secrets.
    """

    __tablename__ = "password_entries"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    login: Mapped[str] = mapped_column(String(255), nullable=False, server_default=text("''"))
    password_cipher: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    # Tenant link (optional): some secrets belong to a CUSTOMER's world,
    # not to the user's personal one. Plain column, NOT a FK — the
    # tenants table arrives with the multi-tenant phase (roadmap D),
    # same forward-looking pattern as racks.owner_tenant_id.
    tenant_id: Mapped[int | None] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class RoleRecord(Base):
    """Catalog of roles (seeded: admin, operator, user)."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    description: Mapped[str | None] = mapped_column(String(255))

    users: Mapped[list["UserRecord"]] = relationship(back_populates="role_ref")


class UserRecord(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    # None for OIDC users (no local password)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    must_change_password: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    email: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(128))
    avatar: Mapped[str | None] = mapped_column(Text)
    # Bumped on every avatar change; reported by the heartbeat so other
    # browsers/tabs of the same user can live-reload the image from /avatar.
    avatar_version: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    language: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'en'"))
    # UI theme preference: 'light' or 'dark' (applied at login by the frontend).
    theme: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'light'"))
    # Per-user UI preferences as a JSON blob (sidebar width, dcim splitter
    # widths, plan height, carte/plan toggle choice...). Synced by the
    # frontend through /me/ui-prefs so they survive logout / new browsers.
    ui_prefs: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Federated identity: where the credentials live, and the external subject
    # (the 'sub' claim of the OIDC ID token) when auth_provider == 'oidc'.
    auth_provider: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'local'"), index=True)
    external_subject: Mapped[str | None] = mapped_column(String(255))
    idp_id: Mapped[int | None] = mapped_column(ForeignKey("identity_providers.id"))
    # TOTP two-factor (admins): the base32 secret, inert until totp_enabled
    # is set by /auth/2fa/enable (a setup secret nobody confirms is dead).
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_enabled: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))

    role_ref: Mapped["RoleRecord"] = relationship(lazy="joined")
    sessions: Mapped[list["SessionRecord"]] = relationship(back_populates="user")
    # The provider the account is federated through (None for local users).
    idp_ref: Mapped["IdentityProviderRecord | None"] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_users_oidc_identity", "idp_id", "external_subject", unique=True),
    )

    @property
    def role(self) -> str:
        return self.role_ref.name


class IdentityProviderRecord(Base):
    """An external OIDC identity provider (e.g. a Keycloak realm).

    Managed by admins from the frontend 'Providers' page; the login page lists
    every enabled provider as an alternative to local credentials.
    """

    __tablename__ = "identity_providers"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    issuer_url: Mapped[str] = mapped_column(String(255), nullable=False)
    client_id: Mapped[str] = mapped_column(String(128), nullable=False)
    client_secret: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    auto_create_users: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    default_role: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'user'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class SessionRecord(Base):
    """One authenticated client (web browser, automation, CLI...).

    Created on login, refreshed by heartbeats, revoked on logout — this is the
    table that answers "who is connected?".
    """

    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: secrets.token_hex(16))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    client: Mapped[str] = mapped_column(String(32), nullable=False, server_default=text("'web'"))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_activity: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Refresh-token rotation anchor: hash of the LATEST refresh token issued
    # for this session. A presented token that no longer matches is a replay
    # (see /auth/refresh) — the session is then revoked as compromised.
    refresh_token_hash: Mapped[str | None] = mapped_column(String(64))
    # Time-limited admin elevation (2FA): while this is in the future the
    # session may use admin-only endpoints; it dies with the session.
    elevated_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped["UserRecord"] = relationship(back_populates="sessions", lazy="joined")

    @property
    def username(self) -> str:
        return self.user.username

    @property
    def auth_provider(self) -> str:
        return "idp" if self.user.idp_id else "local"

    @property
    def idp_name(self) -> str | None:
        return self.user.idp_ref.name if self.user.idp_ref else None

    @property
    def has_avatar(self) -> bool:
        return bool(self.user.avatar)

    @property
    def avatar_version(self) -> int:
        return self.user.avatar_version or 0


class AuditLogRecord(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True, default=utcnow)
    action: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[int | None] = mapped_column()
    target: Mapped[str | None] = mapped_column(String(255))
    details: Mapped[str | None] = mapped_column(Text)
    ip: Mapped[str | None] = mapped_column(String(64))


class JobRecord(Base):
    """A unit of work submitted through the API, executed by workers.

    The table doubles as the job queue: the claim endpoint claims rows with
    ``SELECT ... FOR UPDATE SKIP LOCKED`` so N workers can scale horizontally.
    """

    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    params: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True, default="queued")
    priority: Mapped[int] = mapped_column(nullable=False, default=5)
    result: Mapped[dict | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Jobs scheduling (TO_DO.jobs_scheduling): tenant (D6, forward-looking,
    # plain column no FK), the claiming worker, the pinned git commit (D8),
    # the job lease (D7) and the job-token jti (D3).
    tenant_id: Mapped[int | None] = mapped_column(index=True)
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id"), index=True)
    commit_hash: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    job_token_jti: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        Index("ix_jobs_claim", "status", "priority"),
    )


# -- Jobs scheduling platform (TO_DO.jobs_scheduling) --------------------------
#
# Workers are identified API clients (D5): they hold NO database credential,
# only an api_key (hashed at rest like passwords) + a CIDR allowlist. The
# job secret vault is a SEPARATE domain from the personal password vault
# (P6): system-owned secrets, encrypted at rest with the same Fernet layer,
# never readable by a human through the API — only deliverable once to an
# identified worker for a specific job. tenant_id columns are plain indexed
# columns without FK (the tenants table arrives with the multi-tenant
# phase, D6 — same forward-looking pattern as racks.owner_tenant_id).

class WorkerRecord(Base):
    """A worker: an identified client of the API that claims and runs jobs."""

    __tablename__ = "workers"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tenant_id: Mapped[int | None] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    label: Mapped[str | None] = mapped_column(String(255))
    # CIDR allowlist of allowed source IPs (checked at login AND at every
    # sensitive call: claim, credentials).
    cidr_allowlist: Mapped[list | None] = mapped_column(JSON)
    # sha256 of the api_key (high-entropy random): the key itself is shown
    # once at creation and never stored.
    api_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    is_active: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the stale alert was last raised (avoids audit spam every tick).
    stale_alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class JobSecretRecord(Base):
    """A system-owned secret (deploy key, target credential…), encrypted at
    rest. P6: no endpoint ever returns the plaintext to a human."""

    __tablename__ = "job_secrets"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tenant_id: Mapped[int | None] = mapped_column(index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    description: Mapped[str | None] = mapped_column(Text)
    # Fernet token (AES-CBC+HMAC, fresh IV per save) — see app/core/vault.py.
    ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    rotation_hint: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class JobSecretLinkRecord(Base):
    """job_type -> secret_id: THE delivery perimeter (D2). A job of this
    type can never receive secrets outside its links."""

    __tablename__ = "job_secret_links"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    tenant_id: Mapped[int | None] = mapped_column(index=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    secret_id: Mapped[int] = mapped_column(ForeignKey("job_secrets.id"), nullable=False, index=True)

    secret: Mapped["JobSecretRecord"] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_job_secret_links_scope", "job_type", "tenant_id"),
    )


class JobSourceRecord(Base):
    """Git source of a job_type (chantier 4): the worker fetches the pinned
    commit with the deploy key, which is itself a job secret."""

    __tablename__ = "job_sources"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    repo_url: Mapped[str] = mapped_column(String(500), nullable=False)
    branch: Mapped[str] = mapped_column(String(128), nullable=False, server_default=text("'main'"))
    deploy_key_secret_id: Mapped[int] = mapped_column(ForeignKey("job_secrets.id"), nullable=False)
    entrypoint: Mapped[str] = mapped_column(String(255), nullable=False, server_default=text("'run.sh'"))
    lockfile: Mapped[str] = mapped_column(String(128), nullable=False, server_default=text("'requirements.txt'"))
    default_ref: Mapped[str | None] = mapped_column(String(128))


class JobTypeRecord(Base):
    """Registry of job types: per-type execution policy (D1 idempotent flag,
    D3 redelivery window, max duration used for the job JWT exp)."""

    __tablename__ = "job_types"

    job_type: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str | None] = mapped_column(Text)
    max_duration_seconds: Mapped[int] = mapped_column(nullable=False, server_default=text("900"))
    redelivery_window_seconds: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    idempotent: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))


class JobTokenRecord(Base):
    """One job JWT's jti: anti-replay anchor (D3/D4). Status active ->
    consumed (one-shot) / delivered (re-deliverable within the window) /
    revoked (cancel, worker kick)."""

    __tablename__ = "job_tokens"

    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), nullable=False, index=True)
    worker_id: Mapped[int | None] = mapped_column(ForeignKey("workers.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True,
                                       server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # End of the redelivery window (D3): None = one-shot strict.
    delivered_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivery_count: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))


class JobLogRecord(Base):
    """Scrubbed capture of a job's stdout/stderr (chantier 8), stored in
    Postgres with the rest (one DB, one backup). Full log reads are
    admin+elevation only; retention is purged by the maintenance job."""

    __tablename__ = "job_logs"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("jobs.id"), nullable=False, unique=True, index=True)
    log: Mapped[str] = mapped_column(Text, nullable=False)
    truncated: Mapped[bool] = mapped_column(nullable=False, server_default=text("false"))
    bytes: Mapped[int] = mapped_column(nullable=False, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)


class SettingRecord(Base):
    """Global application settings (key/value), e.g. the custom logo."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text)


class ScheduleRecord(Base):
    """CRON-based recurring job submission, consumed by the scheduler."""

    __tablename__ = "schedules"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    cron: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(nullable=False, server_default=text("true"))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What to do with occurrences missed while the central was down (6.4):
    # catch_up | skip | alert.
    missed_policy: Mapped[str] = mapped_column(String(16), nullable=False,
                                               server_default=text("'alert'"))


class ActivityRecord(Base):
    """One user navigation in the frontend (sub-page visited).

    Written by POST /activity on every path change; aggregated by
    GET /activity/users into the per-user 4-hour mini bar chart. Rows older
    than 48h are trimmed opportunistically — the raw granularity is only
    needed for the activity sparkline, the audit log keeps the durable
    business trail.
    """

    __tablename__ = "activity_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(nullable=False, index=True)
    # Which browser/client emitted the navigation (JWT 'sid'): lets
    # GET /activity/sessions split a user's activity per session (Chrome
    # vs Firefox vs automation client). Kept as a plain column, not a FK —
    # sessions are purged after 7 days while activity is trimmed after 48h.
    session_id: Mapped[str | None] = mapped_column(String(36), index=True)
    path: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)


class EventLogRecord(Base):
    """Operational log of the realtime (SSE/LISTEN) machinery.

    Anything that perturbs event delivery — dropped events (slow consumer),
    LISTEN bridge disconnects, replay gaps — is persisted here so an admin
    can diagnose "live updates sometimes lag" from the App Settings page
    instead of guessing. Kept separate from the audit log, which tracks
    business actions, not plumbing.
    """

    __tablename__ = "event_log"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False)  # info | warning | error
    source: Mapped[str] = mapped_column(String(32), nullable=False)  # sse | listen
    message: Mapped[str] = mapped_column(Text, nullable=False)


# -- DCIM (datacenter inventory) --------------------------------------------
#
# Phase A of the DCIM/CMDB roadmap (see AGENTS.md §7): the physical hierarchy
# sites → rooms/datacenters → racks → devices, with a model catalog
# (rack_models / device_models) that carries the technical characteristics,
# plus generic attachments (quotes, purchase orders, maintenance documents).
#
# Ownership: a racked object belongs either to the OPERATOR (the company
# running the datacenters) or to a TENANT (colocation: a client deposits its
# own hardware and rents rack space). The tenants table does not exist yet —
# owner_tenant_id is therefore a plain indexed column, not a FK; the
# multi-tenant phase (roadmap step D) will add the FK. Same trade-off as
# activity_events.session_id: keep the column, constrain it later.

class SiteRecord(Base):
    """A logical grouping of rooms/datacenters — a pure NAME: sites
    have no address and no GPS of their own (v8.24), the rooms carry
    both, and a site without placed rooms simply is not on the map."""

    __tablename__ = "sites"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Soft delete (v8.25): NULL = alive. DELETE endpoints only set this
    # timestamp (the row is restorable via POST .../restore — Ctrl+Z undo);
    # the global ORM filter below hides soft-deleted rows from every SELECT.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    rooms: Mapped[list["RoomRecord"]] = relationship(back_populates="site", order_by="RoomRecord.id")


class RoomRecord(Base):
    """A room or datacenter inside a site."""

    __tablename__ = "rooms"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Physical address of the ROOM (moved from sites, v8.24): a site is
    # just a group, each room sits at its own place.
    address: Mapped[str | None] = mapped_column(String(255))
    # Position on the map: the room's own point (a room without
    # coordinates is simply not on the map).
    latitude: Mapped[float | None] = mapped_column()
    longitude: Mapped[float | None] = mapped_column()
    # Rectangular footprint (meters) for the 2D room plan: x along the
    # width, y along the length (top-left origin).
    width_m: Mapped[float | None] = mapped_column()
    length_m: Mapped[float | None] = mapped_column()
    height_m: Mapped[float | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Soft delete (v8.25): NULL = alive. DELETE endpoints only set this
    # timestamp (the row is restorable via POST .../restore — Ctrl+Z undo);
    # the global ORM filter below hides soft-deleted rows from every SELECT.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    site: Mapped["SiteRecord"] = relationship(back_populates="rooms")
    racks: Mapped[list["RackRecord"]] = relationship(back_populates="room", order_by="RackRecord.name")
    stocks: Mapped[list["StockRecord"]] = relationship(
        back_populates="room", order_by="StockRecord.name")


class RackModelRecord(Base):
    """Catalog of rack models: 42U/48U, dimensions, power feeds, door lock…"""

    __tablename__ = "rack_models"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    brand: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    u_size: Mapped[int] = mapped_column(nullable=False)
    width_mm: Mapped[int | None] = mapped_column()
    depth_mm: Mapped[int | None] = mapped_column()
    # Number of electrical feeds/ways (e.g. 2 for A+B redundant).
    power_feeds: Mapped[int | None] = mapped_column()
    door_lock: Mapped[bool | None] = mapped_column()
    # Free-form characteristics (cooling, max weight, front/rear split…).
    specs: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class DeviceModelRecord(Base):
    """Catalog of device models: servers, switches, storage, patch panels…"""

    __tablename__ = "device_models"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # server | switch | storage | patchpanel | other (see shared.enums.DeviceCategory)
    category: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    brand: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(128), nullable=False)
    height_u: Mapped[int] = mapped_column(nullable=False, server_default=text("1"))
    width_mm: Mapped[int | None] = mapped_column()
    depth_mm: Mapped[int | None] = mapped_column()
    power_supplies: Mapped[int | None] = mapped_column()
    psu_watts: Mapped[int | None] = mapped_column()
    # PDU models only: number of outlets (sockets) — one clickable dot
    # per outlet in the graphical rear view.
    outlet_count: Mapped[int | None] = mapped_column()
    specs: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class RackRecord(Base):
    """A physical rack installed in a room."""

    __tablename__ = "racks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id"), nullable=False, index=True)
    rack_model_id: Mapped[int] = mapped_column(ForeignKey("rack_models.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    # Position on the room's 2D PLAN (meters, top-left corner from the
    # room's top-left): x along width_m, y along length_m. None = unplaced.
    x_m: Mapped[float | None] = mapped_column()
    y_m: Mapped[float | None] = mapped_column()
    # Front-face direction in degrees: 0 | 90 | 180 | 270 (clockwise,
    # 0 = front facing "down"/south of the plan). None behaves as 0.
    rotation: Mapped[int | None] = mapped_column()
    # 'operator' (operator-owned rack) or 'tenant' (colocation cage/partition).
    owner_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'operator'"))
    # Plain column, NOT a FK: the tenants table arrives with the multi-tenant
    # phase (roadmap D). See the comment at the top of the DCIM section.
    owner_tenant_id: Mapped[int | None] = mapped_column(index=True)
    # active | reserved | decommissioned
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default=text("'active'"))
    acquisition_cost: Mapped[float | None] = mapped_column()
    # Max electrical power the rack may draw (feeds A+B combined), in
    # watts. Nullable: when unset the utilization gauge shows watts only.
    max_power_w: Mapped[float | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Soft delete (v8.25): NULL = alive. DELETE endpoints only set this
    # timestamp (the row is restorable via POST .../restore — Ctrl+Z undo);
    # the global ORM filter below hides soft-deleted rows from every SELECT.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    room: Mapped["RoomRecord"] = relationship(back_populates="racks")
    rack_model: Mapped["RackModelRecord"] = relationship(lazy="joined")
    devices: Mapped[list["DeviceRecord"]] = relationship(back_populates="rack", order_by="DeviceRecord.rack_position_start")

    @property
    def u_size(self) -> int:
        return self.rack_model.u_size


class StockRecord(Base):
    """A named stock inside a room (or datacenter): spare, non-racked
    hardware lives here. A room may only rack devices coming from stocks
    of the SAME SITE (enforced by the API)."""

    __tablename__ = "stocks"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id", ondelete="CASCADE"),
                                         nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 nullable=False, default=utcnow)
    # Soft delete (v8.25): NULL = alive. DELETE endpoints only set this
    # timestamp (the row is restorable via POST .../restore — Ctrl+Z undo);
    # the global ORM filter below hides soft-deleted rows from every SELECT.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    room: Mapped["RoomRecord"] = relationship(back_populates="stocks")
    devices: Mapped[list["DeviceRecord"]] = relationship(back_populates="stock")


class DeviceRecord(Base):
    """A physical device, racked or in stock."""

    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_model_id: Mapped[int] = mapped_column(ForeignKey("device_models.id"), nullable=False)
    serial: Mapped[str | None] = mapped_column(String(128))
    hostname: Mapped[str | None] = mapped_column(String(255), index=True)
    # None = not racked (spare/stock); set = racked in that rack at that U.
    rack_id: Mapped[int | None] = mapped_column(ForeignKey("racks.id"), index=True)
    rack_position_start: Mapped[int | None] = mapped_column()  # bottom U, 1-based
    # None = not in a named stock (loose spare); set = in that stock.
    stock_id: Mapped[int | None] = mapped_column(
        ForeignKey("stocks.id", ondelete="SET NULL"), index=True)
    owner_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'operator'"))
    owner_tenant_id: Mapped[int | None] = mapped_column(index=True)  # see RackRecord
    # active | stock | maintenance | decommissioned
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default=text("'active'"))
    # Cost for the operator (purchase price); the billed cost to the client
    # lives in the contracts/contract_lines tables (roadmap A-bis).
    acquisition_cost: Mapped[float | None] = mapped_column()
    # Power/mounting (v8.x power phase): 'front' (default — occupies U slots,
    # counted by the occupancy endpoint) or 'rear' (drawn on the rear
    # elevation; with side set, a full-height 0U vertical bar, no U needed).
    face: Mapped[str] = mapped_column(String(8), nullable=False,
                                       server_default=text("'front'"))
    side: Mapped[str | None] = mapped_column(String(8))   # left | right
    # PDU devices only: rack feed ('A'|'B') the PDU inlet is plugged into.
    feed: Mapped[str | None] = mapped_column(String(1))
    # Rated max power of the device in watts (PDU: rating of its outlets;
    # server: PSU rating). Nullable — the power view compares the sum of
    # connected devices against the rack/feed capacity.
    max_power_w: Mapped[float | None] = mapped_column()
    specs: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Soft delete (v8.25): NULL = alive. DELETE endpoints only set this
    # timestamp (the row is restorable via POST .../restore — Ctrl+Z undo);
    # the global ORM filter below hides soft-deleted rows from every SELECT.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    device_model: Mapped["DeviceModelRecord"] = relationship(lazy="joined")
    rack: Mapped["RackRecord | None"] = relationship(back_populates="devices")
    stock: Mapped["StockRecord | None"] = relationship(back_populates="devices")

    @property
    def height_u(self) -> int:
        return self.device_model.height_u


class RoomPowerSourceRecord(Base):
    """Electrical power SOURCE of a room — at most two, side 'A'/'B'
    (unique per room). A rack PDU with feed='A' is plugged into the
    room's source A. max_power_w NULL = unknown rating."""

    __tablename__ = "room_power_sources"
    __table_args__ = (
        # PARTIAL unique index: soft-deleted rows (deleted_at set) must NOT
        # block re-creating a source on the same side — a plain
        # UniqueConstraint would keep occupying (room_id, side) forever.
        Index("uq_room_power_sources_room_side_alive", "room_id", "side",
              unique=True,
              postgresql_where=text("deleted_at IS NULL"),
              sqlite_where=text("deleted_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    room_id: Mapped[int] = mapped_column(ForeignKey("rooms.id"),
                                         nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(1), nullable=False)  # A | B
    label: Mapped[str | None] = mapped_column(String(128))
    # 'primary' | 'redundant' (NetBox PowerFeed.type)
    type: Mapped[str] = mapped_column(String(16), nullable=False,
                                      server_default=text("'primary'"))
    # 'ac' | 'dc' (NetBox PowerFeed.supply)
    supply: Mapped[str] = mapped_column(String(8), nullable=False,
                                        server_default=text("'ac'"))
    # fed by a UPS (NetBox models the UPS as equipment upstream of the
    # panel; here a pragmatic flag on the source)
    ups: Mapped[bool] = mapped_column(nullable=False,
                                      server_default=false())
    max_power_w: Mapped[float | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    # Soft delete like the other DCIM rows (undo = POST .../restore)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    room: Mapped["RoomRecord"] = relationship()


class AttachmentRecord(Base):
    """A document (quote, purchase order, maintenance, invoice) linked to any
    DCIM entity via (entity_type, entity_id) — polymorphic, no FK."""

    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # rack | device | site | room | rack_model | device_model
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    entity_id: Mapped[int] = mapped_column(nullable=False)
    # quote | po | maintenance | invoice
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime: Mapped[str | None] = mapped_column(String(128))
    data: Mapped[str] = mapped_column(Text, nullable=False)  # base64
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    __table_args__ = (
        Index("ix_attachments_entity", "entity_type", "entity_id"),
    )


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(get_settings().database_url, echo=False, pool_pre_ping=True)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _session_factory


async def get_session() -> AsyncIterator[AsyncSession]:
    """Request-scoped DB session that COMMITS on success.

    Without the explicit commit, every write flushed during a request (audit
    entries, session records, user updates…) was silently rolled back when the
    session closed — the API looked fine but nothing ever reached the database.
    """
    async with get_session_factory()() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


# -- power (v8.x power phase: panels, feeds, connections) ---------------------
# NetBox-lite (see shared.models.dcim): PowerPanel -> PowerFeed (per rack,
# side A/B) and power_connections edges (PDU outlet -> device PSU) replace
# NetBox's cable objects — the path device->PDU->feed->panel is one join.


class PowerPanelRecord(Base):
    """An electrical panel (tableau électrique) of a site — the furthest
    upstream power element we model (like NetBox's PowerPanel)."""

    __tablename__ = "power_panels"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    site: Mapped["SiteRecord"] = relationship(lazy="joined")
    feeds: Mapped[list["PowerFeedRecord"]] = relationship(back_populates="panel")


class PowerFeedRecord(Base):
    """One feed from a panel to a rack on side 'A' or 'B' (primary /
    redundant). At most one feed per (rack, side)."""

    __tablename__ = "power_feeds"
    __table_args__ = (
        UniqueConstraint("rack_id", "side", name="uq_feed_rack_side"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    panel_id: Mapped[int] = mapped_column(ForeignKey("power_panels.id"), nullable=False, index=True)
    rack_id: Mapped[int] = mapped_column(ForeignKey("racks.id"), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(1), nullable=False)  # A | B
    name: Mapped[str | None] = mapped_column(String(128))
    voltage: Mapped[int | None] = mapped_column()
    amperage: Mapped[float | None] = mapped_column()
    phase: Mapped[str] = mapped_column(String(16), nullable=False, server_default=text("'single'"))
    max_utilization: Mapped[int] = mapped_column(nullable=False, server_default=text("80"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    panel: Mapped["PowerPanelRecord"] = relationship(lazy="joined", back_populates="feeds")
    rack: Mapped["RackRecord"] = relationship()


class PowerConnectionRecord(Base):
    """One power edge: outlet `outlet_index` of PDU `pdu_id` feeds PSU
    `psu_index` of `device_id`, all in the same rack. An outlet and a PSU
    accept at most ONE connection. Links are HARD-deleted (no undo): they
    are pure edges, unlike the DCIM entities above."""

    __tablename__ = "power_connections"
    __table_args__ = (
        UniqueConstraint("pdu_id", "outlet_index", name="uq_conn_outlet"),
        UniqueConstraint("device_id", "psu_index", name="uq_conn_psu"),
        Index("ix_conn_rack", "rack_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    rack_id: Mapped[int] = mapped_column(ForeignKey("racks.id", ondelete="CASCADE"),
                                          nullable=False)
    pdu_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"),
                                         nullable=False)
    outlet_index: Mapped[int] = mapped_column(nullable=False)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"),
                                            nullable=False)
    psu_index: Mapped[int] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    pdu: Mapped["DeviceRecord"] = relationship(lazy="joined",
                                               foreign_keys=[pdu_id])
    device: Mapped["DeviceRecord"] = relationship(lazy="joined",
                                                  foreign_keys=[device_id])


# -- soft delete ---------------------------------------------------------------
# Every SELECT on a soft-deletable record automatically excludes rows with
# deleted_at set (with_loader_criteria applies to session.get() too —
# verified on SQLAlchemy 2.1). A query can opt out with
# ``.execution_options(include_deleted=True)`` — used by the /restore
# endpoints and the delete endpoints themselves.

SOFT_DELETABLE = (SiteRecord, RoomRecord, RackRecord, StockRecord, DeviceRecord,
                  PowerPanelRecord, PowerFeedRecord, RoomPowerSourceRecord)


@event.listens_for(OrmSession, "do_orm_execute")
def _soft_delete_filter(state) -> None:
    if state.is_select and not state.execution_options.get("include_deleted"):
        for cls in SOFT_DELETABLE:
            state.statement = state.statement.options(
                with_loader_criteria(cls, lambda c: c.deleted_at.is_(None),
                                     include_aliases=True))
