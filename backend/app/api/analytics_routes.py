from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import select

from app.api.recovery_routes import authenticated_operator
from app.db.session import SessionLocal
from app.models.incident import Incident, RecoveryAttempt
from app.schemas.analytics import AnalyticsSummary, CategoryFrequency, IncidentFrequency

router = APIRouter(prefix="/api/v1/analytics", tags=["analytics"])


@router.get("/summary", response_model=AnalyticsSummary)
def analytics_summary(
    request: Request,
    operator: Annotated[str, Depends(authenticated_operator)],
    days: Annotated[int, Query(ge=7, le=90)] = 30,
) -> AnalyticsSummary:
    """Aggregate persisted incident and recovery data for an authenticated operator."""
    _ = request, operator
    since = datetime.now(UTC) - timedelta(days=days)
    with SessionLocal() as session:
        incidents = session.scalars(
            select(Incident).where(Incident.created_at >= since)
        ).all()
        attempts = session.scalars(
            select(RecoveryAttempt)
            .join(Incident, RecoveryAttempt.incident_id == Incident.id)
            .where(Incident.created_at >= since)
        ).all()

    daily = Counter(item.created_at.date() for item in incidents)
    categories = Counter(item.category for item in incidents)
    successful = [item for item in attempts if item.outcome == "succeeded"]
    failed = [item for item in attempts if item.outcome in {"failed", "denied"}]
    incident_by_id = {item.id: item for item in incidents}
    durations = [
        (item.completed_at - incident_by_id[item.incident_id].created_at).total_seconds() / 60
        for item in successful
        if item.completed_at is not None and item.incident_id in incident_by_id
    ]
    date_start = datetime.now(UTC).date() - timedelta(days=days - 1)
    frequency = [
        IncidentFrequency(day=date_start + timedelta(days=offset), count=daily[date_start + timedelta(days=offset)])
        for offset in range(days)
    ]
    return AnalyticsSummary(
        period_days=days,
        incident_count=len(incidents),
        open_incidents=sum(item.status == "open" for item in incidents),
        resolved_incidents=sum(item.status == "resolved" for item in incidents),
        incident_frequency=frequency,
        category_frequency=[
            CategoryFrequency(category=category, count=count)
            for category, count in sorted(categories.items())
        ],
        recovery_attempts=len(attempts),
        successful_recoveries=len(successful),
        failed_recoveries=len(failed),
        recovery_success_rate=(len(successful) / len(attempts)) if attempts else None,
        mean_time_to_recovery_minutes=(sum(durations) / len(durations)) if durations else None,
    )

