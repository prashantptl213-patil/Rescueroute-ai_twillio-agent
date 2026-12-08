"""Providers in PostgreSQL: seeding the synthetic set and loading it for matching."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.agent.state import ServiceCategory
from app.database import models as m
from app.services.providers import Provider


async def seed_providers(sessionmaker: async_sessionmaker[AsyncSession], providers: list[Provider]) -> int:
    """Insert providers whose code does not exist yet. Returns how many were added."""
    async with sessionmaker() as session, session.begin():
        existing = set((await session.scalars(select(m.Provider.code))).all())
        added = 0
        for p in providers:
            if p.provider_id in existing:
                continue
            row = m.Provider(
                code=p.provider_id,
                name=p.name,
                latitude=p.latitude,
                longitude=p.longitude,
                rating=p.rating,
                base_price_factor=Decimal(str(p.base_price_factor)),
                price_per_km=Decimal(str(p.price_per_km)),
                currency=p.currency,
                service_radius_km=p.service_radius_km,
                max_active_jobs=p.max_active_jobs,
                current_active_jobs=p.current_active_jobs,
                is_available=p.available,
                simulated=p.simulated,
                services=[m.ProviderService(category=c.value) for c in sorted(p.services)],
                availability=(
                    [m.ProviderAvailability(weekday=d, opens_at=p.opens, closes_at=p.closes) for d in range(7)]
                    if p.opens is not None and p.closes is not None
                    else []
                ),
            )
            session.add(row)
            added += 1
    return added


async def load_providers(sessionmaker: async_sessionmaker[AsyncSession]) -> list[Provider]:
    """All providers with current capacity, in the form the matching code uses."""
    async with sessionmaker() as session:
        rows = (
            await session.scalars(
                select(m.Provider).options(selectinload(m.Provider.services), selectinload(m.Provider.availability))
            )
        ).all()
    providers = []
    for row in rows:
        # Opening hours are stored per weekday; the demo set uses the same hours every day.
        hours = row.availability[0] if row.availability else None
        providers.append(
            Provider(
                provider_id=row.code,
                name=row.name,
                latitude=row.latitude,
                longitude=row.longitude,
                services=frozenset(ServiceCategory(s.category) for s in row.services),
                available=row.is_available,
                rating=row.rating,
                base_price_factor=float(row.base_price_factor),
                price_per_km=float(row.price_per_km),
                service_radius_km=row.service_radius_km,
                max_active_jobs=row.max_active_jobs,
                current_active_jobs=row.current_active_jobs,
                opens=hours.opens_at if hours else None,
                closes=hours.closes_at if hours else None,
                currency=row.currency,
                simulated=row.simulated,
            )
        )
    return sorted(providers, key=lambda p: p.provider_id)
