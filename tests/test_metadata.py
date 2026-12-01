from services.metadata import persist_metadata, restore_metadata, sync_metadata


def test_spike_alerts_and_hashtags_round_trip_through_sqlite(app):
    sync_metadata["live_hashtags"] = ["#Keep"]
    sync_metadata["live_hashtag_entries"] = [{"hashtag": "#Keep", "volume": 12}]
    sync_metadata["live_hashtag_volumes"] = {"#Keep": 12}
    sync_metadata["live_hashtags_refreshed_at"] = "2026-11-12T10:00:00"
    sync_metadata["spike_alerts"] = [{"title": "Trend Spike: #Keep", "level": "HIGH"}]
    sync_metadata["spike_alert_total"] = 4
    sync_metadata["high_volume_total"] = 2
    persist_metadata()

    sync_metadata.update({
        "live_hashtags": [], "live_hashtags_refreshed_at": None, "live_hashtag_entries": [],
        "live_hashtag_volumes": {}, "spike_alerts": [], "spike_alert_total": 0, "high_volume_total": 0,
    })
    restore_metadata()
    assert sync_metadata["live_hashtags"] == ["#Keep"]
    assert sync_metadata["spike_alerts"][0]["title"] == "Trend Spike: #Keep"
    assert sync_metadata["spike_alert_total"] == 4
