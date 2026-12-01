# backend/services/metadata.py
import json

sync_metadata = {
    "last_updated": "Initializing...",
    "live_hashtags": [],
    "live_hashtags_refreshed_at": None,
    "live_hashtag_entries": [],
    "live_hashtag_volumes": {},
    "spike_alerts": [],
    "spike_alert_total": 0,
    "high_volume_total": 0,
}

_PERSIST_KEYS = (
    "live_hashtags",
    "live_hashtags_refreshed_at",
    "live_hashtag_entries",
    "live_hashtag_volumes",
    "spike_alerts",
    "spike_alert_total",
    "high_volume_total",
)


def persist_metadata():
    """Writes spike alerts and live hashtags to SQLite so a restart keeps them."""
    from database.db import db
    from database.models import DashboardState

    payload = {key: sync_metadata.get(key) for key in _PERSIST_KEYS}
    row = DashboardState.query.filter_by(key="sync").first()
    encoded = json.dumps(payload)
    if row is None:
        db.session.add(DashboardState(key="sync", value=encoded))
    else:
        row.value = encoded
    db.session.commit()


def restore_metadata():
    from database.models import DashboardState

    row = DashboardState.query.filter_by(key="sync").first()
    if row is None or not row.value:
        return
    try:
        payload = json.loads(row.value)
    except json.JSONDecodeError:
        return
    for key in _PERSIST_KEYS:
        if key in payload:
            sync_metadata[key] = payload[key]
