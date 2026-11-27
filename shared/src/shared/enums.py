"""Enumerations shared by the backend, the frontend and external clients."""

from __future__ import annotations

import enum


class UserRole(str, enum.Enum):
    """Role-based access control levels (values are stable API identifiers)."""

    ADMIN = "admin"
    OPERATOR = "operator"
    USER = "user"


class AuthProvider(str, enum.Enum):
    """Where a user's credentials come from."""

    LOCAL = "local"  # username + password stored locally
    OIDC = "oidc"    # external identity provider (Keycloak, etc.)


class AuditAction(str, enum.Enum):
    """Stable identifiers for actions recorded in the audit trail."""

    LOGIN = "login"
    LOGIN_FAILED = "login_failed"
    OIDC_LOGIN = "oidc_login"
    IDP_CREATED = "idp_created"
    IDP_UPDATED = "idp_updated"
    IDP_DELETED = "idp_deleted"
    LOGOUT = "logout"
    PASSWORD_CHANGED = "password_changed"
    PASSWORD_RESET = "password_reset"
    USER_CREATED = "user_created"
    USER_DELETED = "user_deleted"
    ROLE_CHANGED = "role_changed"
    USER_ACTIVATED = "user_activated"
    USER_DEACTIVATED = "user_deactivated"
    PROFILE_UPDATED = "profile_updated"
    LANGUAGE_CHANGED = "language_changed"
    THEME_CHANGED = "theme_changed"
    SESSION_REVOKED = "session_revoked"
    REFRESH_REUSED = "refresh_reused"
    JOB_SUBMITTED = "job_submitted"
    JOB_CANCELLED = "job_cancelled"
    DCIM_SITE_CREATED = "dcim_site_created"
    DCIM_SITE_UPDATED = "dcim_site_updated"
    DCIM_SITE_DELETED = "dcim_site_deleted"
    DCIM_ROOM_CREATED = "dcim_room_created"
    DCIM_ROOM_UPDATED = "dcim_room_updated"
    DCIM_ROOM_DELETED = "dcim_room_deleted"
    DCIM_RACK_CREATED = "dcim_rack_created"
    DCIM_RACK_UPDATED = "dcim_rack_updated"
    DCIM_RACK_DELETED = "dcim_rack_deleted"
    DCIM_DEVICE_CREATED = "dcim_device_created"
    DCIM_DEVICE_UPDATED = "dcim_device_updated"
    DCIM_DEVICE_DELETED = "dcim_device_deleted"
    DCIM_MODEL_CREATED = "dcim_model_created"
    DCIM_MODEL_UPDATED = "dcim_model_updated"
    DCIM_MODEL_CLONED = "dcim_model_cloned"
    DCIM_MODEL_DELETED = "dcim_model_deleted"
    DCIM_ATTACHMENT_ADDED = "dcim_attachment_added"
    DCIM_ATTACHMENT_DELETED = "dcim_attachment_deleted"
    DCIM_STOCK_CREATED = "dcim_stock_created"
    DCIM_STOCK_UPDATED = "dcim_stock_updated"
    DCIM_STOCK_DELETED = "dcim_stock_deleted"
    DCIM_SITE_RESTORED = "dcim_site_restored"
    DCIM_ROOM_RESTORED = "dcim_room_restored"
    DCIM_RACK_RESTORED = "dcim_rack_restored"
    DCIM_DEVICE_RESTORED = "dcim_device_restored"
    DCIM_STOCK_RESTORED = "dcim_stock_restored"
    PASSWORD_ENTRY_CREATED = "password_entry_created"
    PASSWORD_ENTRY_UPDATED = "password_entry_updated"
    PASSWORD_ENTRY_DELETED = "password_entry_deleted"
    PASSWORD_REVEALED = "password_revealed"
    PASSWORD_REVEAL_FAILED = "password_reveal_failed"
    TWOFA_ENABLED = "twofa_enabled"
    TWOFA_DISABLED = "twofa_disabled"
    TWOFA_FAILED = "twofa_failed"
    ELEVATED = "elevated"
    ELEVATION_FAILED = "elevation_failed"


class JobStatus(str, enum.Enum):
    """Lifecycle of an asynchronous job executed by the workers."""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SessionStatus(str, enum.Enum):
    """Lifecycle of a user session tracked by the backend."""

    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class DeviceCategory(str, enum.Enum):
    """Kind of a DCIM device model (stable API identifiers)."""

    SERVER = "server"
    SWITCH = "switch"
    STORAGE = "storage"
    PATCHPANEL = "patchpanel"
    OTHER = "other"


class OwnerType(str, enum.Enum):
    """Who owns a physical DCIM object.

    'operator': the datacenter operator's own hardware. 'tenant': colocation —
    a client deposited its hardware and rents the rack space (see AGENTS.md §7).
    """

    OPERATOR = "operator"
    TENANT = "tenant"


class AttachmentKind(str, enum.Enum):
    """Document kinds attachable to a DCIM entity."""

    QUOTE = "quote"
    PO = "po"
    MAINTENANCE = "maintenance"
    INVOICE = "invoice"
