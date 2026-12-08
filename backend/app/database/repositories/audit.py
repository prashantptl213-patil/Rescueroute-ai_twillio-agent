"""Audit log entries for actions outside a larger transaction."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import models as m


async def record_audit(
    sessionmaker: async_sessionmaker[AsyncSession],
    *,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str,
    details: dict[str, Any] | None = None,
) -> None:
    async with sessionmaker() as session, session.begin():
        session.add(
            m.AuditLog(actor=actor, action=action, entity_type=entity_type, entity_id=entity_id, details=details)
        )
