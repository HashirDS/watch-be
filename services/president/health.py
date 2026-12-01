"""Per-connector health for /api/health/sources, built from watch_fetch_log."""
import os
from datetime import datetime, timedelta

from sqlalchemy import func

from database.models import WatchFetchLog

from .runner import connectors


def president_sources(now=None):
    now = now or datetime.utcnow()
    since = now - timedelta(hours=24)
    latest_ids = dict(
        WatchFetchLog.query.with_entities(WatchFetchLog.source_name, func.max(WatchFetchLog.id))
        .group_by(WatchFetchLog.source_name).all()
    )
    latest = {row.source_name: row for row in WatchFetchLog.query.filter(WatchFetchLog.id.in_(latest_ids.values())).all()}
    throttles = dict(
        WatchFetchLog.query.with_entities(WatchFetchLog.source_name, func.count(WatchFetchLog.id))
        .filter(WatchFetchLog.status == "throttled", WatchFetchLog.started_at >= since)
        .group_by(WatchFetchLog.source_name).all()
    )
    out = {}
    for connector in connectors():
        row = latest.get(connector.name)
        missing_env = [name for name in connector.requires_env if not os.getenv(name)]
        if not connector.enabled:
            status = "disabled"
        elif row is None:
            status = "pending"  # not run yet since start-up
        else:
            status = row.status
        out[f"president:{connector.name}"] = {
            "status": status,
            "last_status": status,
            "last_run_at": row.started_at.isoformat() + "Z" if row else None,
            "items_fetched": row.items_fetched if row else None,
            "items_matched": row.items_matched if row else None,
            "http_status": row.http_status if row else None,
            "last_error": row.error_text if row else (getattr(connector, "reason", None) or None),
            "throttle_count_24h": throttles.get(connector.name, 0),
            "interval_s": connector.interval_s,
            "enabled": connector.enabled,
            "missing_env": missing_env,
        }
    return out
