"""Internal notification module (D11).

An alert = an audit line + an SSE event (real-time frontend) + a health
badge source — emitted through ONE extensible interface. Emitters are the
jobs/workers chantiers (worker_stale, lease_expired, source_mismatch,
secret_delivery_denied, job failed during an outage...); channels are a
list of classes, SSE+audit being the first. External channels (email,
webhook...) are out of the initial perimeter BUT adding one = writing one
class and registering it — no refactor of this module.

Usage:

    from app.notifications import emit_alert
    await emit_alert(session, "lease_expired", severity="warning",
                     title="Job lease expired", details=f"job #{job.id}",
                     job_id=job.id)
"""

from __future__ import annotations

import logging
from typing import Any, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from app.events import notify_event
from app.services import record
from shared.enums import AuditAction

logger = logging.getLogger(__name__)


class NotificationChannel(Protocol):
    """A delivery channel for alerts. Implementations must never raise."""

    name: str

    async def send(self, session: AsyncSession, alert: dict[str, Any]) -> None: ...


class SseAuditChannel:
    """First channel: audit trail (durable) + SSE event `alert` (real-time
    frontend badge)."""

    name = "sse+audit"

    async def send(self, session: AsyncSession, alert: dict[str, Any]) -> None:
        await record(
            session,
            AuditAction.ALERT_RAISED,
            username=alert.get("username", "system"),
            target=alert.get("kind"),
            details=f"{alert.get('severity')}: {alert.get('title')}"
                    + (f" — {alert['details']}" if alert.get("details") else ""),
            ip=alert.get("ip"),
        )
        await notify_event(
            session, "alert",
            kind=alert.get("kind"), severity=alert.get("severity", "warning"),
            title=alert.get("title", ""), details=alert.get("details"),
            job_id=alert.get("job_id"), worker_id=alert.get("worker_id"),
        )


_channels: list[NotificationChannel] = [SseAuditChannel()]


def register_channel(channel: NotificationChannel) -> None:
    """Add an external channel (email, webhook...) — one class, no refactor."""
    _channels.append(channel)


async def emit_alert(session: AsyncSession, kind: str, *, severity: str = "warning",
                     title: str, details: str | None = None, job_id: int | None = None,
                     worker_id: int | None = None, username: str = "system",
                     ip: str | None = None) -> None:
    """Emit one alert through every registered channel. Never raises."""
    alert = {
        "kind": kind, "severity": severity, "title": title, "details": details,
        "job_id": job_id, "worker_id": worker_id, "username": username, "ip": ip,
    }
    for channel in list(_channels):
        try:
            await channel.send(session, alert)
        except Exception:  # noqa: BLE001 — one broken channel must not block the others
            logger.exception("Notification channel %s failed", getattr(channel, "name", "?"))
