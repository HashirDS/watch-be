from pathlib import Path
from datetime import datetime

from services import parsers

TWITTER_TRENDING_HTML = """
<div class="tablo_so">
  <div class="tablo_so_siralama"><span class="tablo_so_sira_no">1</span>
    <span class="tablo_so_word">#محافظ_سندھ_رینجرز</span><span class="tablo_so_volume">0.5</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">-</span><span class="tablo_so_volume">-</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">-</span><span class="tablo_so_volume">-</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">#SymbolOfPrideCDF</span><span class="tablo_so_volume">14</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">Saqib Khan</span><span class="tablo_so_volume">22</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">#NationWithCDF</span><span class="tablo_so_volume">1</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">#SymbolOfPrideCDF</span><span class="tablo_so_volume">9</span></div>
  <div class="tablo_so_siralama"><span class="tablo_so_word">#Big</span><span class="tablo_so_volume">1.2M</span></div>
</div>
"""

TRENDS24_HTML = """
<div class="list-container">
  <h3 class="title" data-timestamp="1794466564.288">Thu Nov 12 2026 06:56:04 GMT+0000</h3>
  <ol class="trend-card__list">
    <li><span class="trend-name"><a href="https://twitter.com/search?q=%23one" class="trend-link">#معدنیات_چور</a><span class="tweet-count" data-count=""></span></span></li>
    <li><span class="trend-name"><a href="#" class="trend-link">Saqib Khan</a><span class="tweet-count" data-count="12500">12K</span></span></li>
    <li><span class="trend-name"><a href="#" class="trend-link">Kohat</a></span></li>
  </ol>
</div>
<div class="list-container">
  <h3 class="title" data-timestamp="1794463449.83">Thu Nov 12 2026 06:04:09 GMT+0000</h3>
  <ol class="trend-card__list">
    <li><span class="trend-name"><a href="#" class="trend-link">Kohat</a></span></li>
    <li><span class="trend-name"><a href="#" class="trend-link">Saqib Khan</a></span></li>
  </ol>
</div>
"""


def test_parse_volume_suffixes_and_plain_numbers():
    assert parsers.parse_volume("14K") == 14_000
    assert parsers.parse_volume("1.2M") == 1_200_000
    assert parsers.parse_volume("5,000+") == 5_000
    assert parsers.parse_volume("200+") == 200
    assert parsers.parse_volume("-") == 0
    assert parsers.parse_volume(None) == 0
    assert parsers.parse_volume("abc") == 0


def test_parse_volume_bare_numbers_can_mean_thousands():
    # twitter-trending.com prints "14" for 14K and "0.5" for 500
    assert parsers.parse_volume("14", default_multiplier=1_000) == 14_000
    assert parsers.parse_volume("0.5", default_multiplier=1_000) == 500
    assert parsers.parse_volume("0k", default_multiplier=1_000) == 0


def test_clean_hashtag_keeps_urdu_and_rejects_junk():
    assert parsers.clean_hashtag("#سلام_پاک_فوج") == "#سلام_پاک_فوج"
    assert parsers.clean_hashtag(" Pakistan Zindabad ") == "#PakistanZindabad"
    assert parsers.clean_hashtag("#12345") == ""
    assert parsers.clean_hashtag("-") == ""
    assert parsers.clean_hashtag("") == ""


def test_split_hashtags_deduplicates_and_keeps_urdu():
    assert parsers.split_hashtags("PSL, #PSL ,کراچی,,") == ["#PSL", "#کراچی"]
    assert parsers.split_hashtags(None) == []


def test_twitter_trending_skips_placeholders_and_scales_volumes():
    rows = parsers.parse_twitter_trending_html(TWITTER_TRENDING_HTML)
    tags = [row["hashtag"] for row in rows]
    assert tags[0] == "#Big"
    assert "#SymbolOfPrideCDF" in tags and "#NationWithCDF" in tags
    assert all(tag.startswith("#") for tag in tags)       # "Saqib Khan" is not a hashtag
    assert len(tags) == len(set(tags)) == 4                # duplicates merged, "-" rows dropped
    by_tag = {row["hashtag"]: row for row in rows}
    assert by_tag["#SymbolOfPrideCDF"]["volume"] == 14_000  # best of 14K and 9K
    assert by_tag["#SymbolOfPrideCDF"]["label"] == "14K"
    assert by_tag["#Big"]["volume"] == 1_200_000
    assert rows[-1]["volume"] == 500


def test_twitter_trending_handles_empty_page():
    assert parsers.parse_twitter_trending_html("<html></html>") == []
    assert parsers.parse_twitter_trending_html("") == []


def test_trends24_cards_have_real_timestamps_and_ranks():
    cards = parsers.parse_trends24_html(TRENDS24_HTML, top_n=10)
    assert len(cards) == 2
    assert cards[0]["captured_at"] == datetime(2026, 11, 12, 6, 56, 4, 288000)
    assert cards[1]["captured_at"] < cards[0]["captured_at"]
    assert [t["rank"] for t in cards[0]["trends"]] == [1, 2, 3]
    assert cards[0]["trends"][1] == {"name": "Saqib Khan", "rank": 2, "volume": 12_500}
    assert cards[0]["trends"][0]["volume"] == 0
    assert parsers.parse_trends24_html(TRENDS24_HTML, top_n=1)[0]["trends"][0]["rank"] == 1


def test_ary_payload_reads_specific_post_envelope():
    payload = {"category_title": "Pakistan", "specific_post": [
        {"ID": 1, "title": "NADRA offers CNIC facility", "excerpt": "Details [&hellip;]",
         "date": "12-Nov-2026", "permalink": "https://arynews.tv/nadra/"},
        {"ID": 2, "title": "", "permalink": "https://arynews.tv/x/"},
    ]}
    items = parsers.parse_ary_payload(payload)
    assert len(items) == 1
    assert items[0]["url"] == "https://arynews.tv/nadra/"
    assert items[0]["published_at"] == "12-Nov-2026"
    assert parsers.parse_ary_payload({"posts": [{"title": "A", "url": "https://a"}]})[0]["title"] == "A"
    assert parsers.parse_ary_payload([{"title": "B", "link": "https://b"}])[0]["url"] == "https://b"
    assert parsers.parse_ary_payload(None) == []


def test_google_trends_entries():
    entries = [
        {"title": "hardik pandya", "ht_approx_traffic": "200+", "published": "Wed, 11 Nov 2026 22:50:00 -0800"},
        {"title": "razaullah", "ht_approx_traffic": "1000+"},
        {"title": "  "},
    ]
    items = parsers.parse_google_trends_entries(entries)
    assert [(i["topic"], i["volume"], i["rank"]) for i in items] == [("hardik pandya", 200, 1), ("razaullah", 1000, 2)]
    assert parsers.GOOGLE_TRENDS_RSS.endswith("/trending/rss")


def test_bluesky_and_mastodon_trends():
    bluesky = parsers.parse_bluesky_trends({"trends": [
        {"topic": "980c", "displayName": "Some Topic", "link": "/profile/x/feed/980c", "postCount": 1166,
         "status": "cooling", "category": "politics"},
        {"topic": "no-name-fallback"},
    ]})
    assert bluesky[0]["topic"] == "Some Topic" and bluesky[0]["volume"] == 1166
    assert bluesky[0]["link"].startswith("https://bsky.app/profile/")
    assert bluesky[1]["topic"] == "no-name-fallback" and bluesky[1]["rank"] == 2

    mastodon = parsers.parse_mastodon_tags([
        {"name": "caturday", "url": "https://mastodon.social/tags/caturday", "history": [{"uses": "321"}]},
        {"name": "nohistory"},
    ])
    assert mastodon[0] == {"topic": "#caturday", "volume": 321, "rank": 1, "link": "https://mastodon.social/tags/caturday"}
    assert mastodon[1]["volume"] == 0
    assert parsers.parse_mastodon_tags({"error": "x"}) == []


def test_gdelt_articles_and_timeline():
    articles = parsers.parse_gdelt_articles({"articles": [
        {"url": "https://dawn.com/a", "title": " Flood warning issued ", "seendate": "20261112T063000Z",
         "domain": "dawn.com", "language": "English", "sourcecountry": "Pakistan"},
        {"url": "", "title": "skip me"},
    ]})
    assert len(articles) == 1
    assert articles[0]["seen_at"] == datetime(2026, 11, 12, 6, 30)
    assert articles[0]["title"] == "Flood warning issued"
    timeline = parsers.parse_gdelt_timeline({"timeline": [{"series": "Article Count", "data": [
        {"date": "20261112T060000Z", "value": 12}, {"date": "bad", "value": 1},
    ]}]})
    assert timeline == [{"t": "2026-11-12T06:00:00Z", "value": 12}]
    assert parsers.parse_gdelt_articles(None) == [] and parsers.parse_gdelt_timeline({}) == []


def test_world_event_parsers():
    quakes = parsers.parse_usgs_earthquakes({"features": [
        {"id": "us1", "properties": {"mag": 5.1, "place": "Hindu Kush", "time": 1794466564000,
                                     "title": "M 5.1 - Hindu Kush", "url": "https://usgs/us1", "tsunami": 0},
         "geometry": {"coordinates": [70.5, 36.4, 180.0]}},
    ]})
    assert quakes[0]["magnitude"] == 5.1 and quakes[0]["lat"] == 36.4 and quakes[0]["lon"] == 70.5
    assert quakes[0]["time"] == "2026-11-12T06:56:04Z" and quakes[0]["tsunami"] is False

    events = parsers.parse_eonet_events({"events": [
        {"id": "EONET_1", "title": "Wildfire X", "link": "https://eonet/1",
         "categories": [{"title": "Wildfires"}],
         "geometry": [{"date": "2026-11-10T00:00:00Z", "coordinates": [1, 2]},
                      {"date": "2026-11-11T00:00:00Z", "coordinates": [3, 4]}]},
    ]})
    assert events[0]["type"] == "Wildfires" and (events[0]["lon"], events[0]["lat"]) == (3, 4)

    alerts = parsers.parse_gdacs_entries([
        {"title": "Green flood alert in Pakistan", "gdacs_alertlevel": "Green", "gdacs_eventtype": "FL",
         "gdacs_country": "Pakistan", "geo_lat": "30.1", "geo_long": "70.2", "link": "https://gdacs/1"},
        {"title": ""},
    ])
    assert len(alerts) == 1 and alerts[0]["lat"] == 30.1 and alerts[0]["alert"] == "Green"


GDACS_GEOJSON_SAMPLE = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [70.2, 30.1]},
            "properties": {
                "eventtype": "FL",
                "eventid": 101,
                "eventname": "Green flood alert in Pakistan",
                "name": "Flood in Pakistan",
                "alertlevel": "Green",
                "country": "Pakistan",
                "fromdate": "2026-11-12T06:00:00",
                "url": {
                    "report": "https://www.gdacs.org/report.aspx?eventid=101",
                    "details": "https://www.gdacs.org/gdacsapi/api/events/geteventdata?eventid=101",
                },
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [1, 2]},
            "properties": {"eventtype": "EQ", "eventid": 102, "eventname": "  "},
        },
    ],
}


def test_gdacs_geojson_reads_report_url_and_skips_empty_titles():
    items = parsers.parse_gdacs_geojson(GDACS_GEOJSON_SAMPLE)
    assert len(items) == 1
    assert items[0]["id"] == "FL-101"
    assert items[0]["type"] == "FL"
    assert items[0]["title"] == "Green flood alert in Pakistan"
    assert items[0]["alert"] == "Green"
    assert items[0]["lat"] == 30.1 and items[0]["lon"] == 70.2
    assert items[0]["url"].endswith("eventid=101")
    assert parsers.parse_gdacs_geojson(None) == []
    assert parsers.GDACS_EVENTS_URL.endswith("/geteventlist/SEARCH")


def test_looks_like_html_detects_homepages_that_replaced_rss():
    assert parsers.looks_like_html("<!DOCTYPE html><html><title>Tribune</title>")
    assert parsers.looks_like_html(b"<html lang='en'><body>not a feed</body></html>")
    assert not parsers.looks_like_html(b"<?xml version='1.0'?><rss><channel></channel></rss>")
    assert not parsers.looks_like_html(None)


# ---- twitter-trending.com, real page saved 2026-11-24 (four tables with headings) ----
REAL_TRENDING = (Path(__file__).parent / "fixtures" / "twitter_trending_pakistan_2026-11-24.html").read_text(encoding="utf-8")


def test_twitter_trending_reads_only_the_last_24_hours_table():
    rows = parsers.parse_twitter_trending_html(REAL_TRENDING)
    tags = [row["hashtag"] for row in rows]
    # The 365-day leaders must not appear as live trends (they did before the fix).
    assert "#2026YearOfImranKhan" not in tags
    assert not any(t.startswith("#سڑکوں_پر_مزاحمت") for t in tags)
    assert "#ArchitectOfStabilityCDF" in tags
    # The table lists some hashtags twice and in two casings; X hashtags are case-insensitive.
    assert len(tags) == len({t.casefold() for t in tags})
    by_tag = {row["hashtag"]: row["volume"] for row in rows}
    assert by_tag["#ArchitectOfStabilityCDF"] == 1_000  # "1" in a thousands table
    shield = [v for k, v in by_tag.items() if k.casefold() == "#shieldofnationcdf"]
    assert shield == [1_000]                              # "1" and "0.5" rows merged, larger kept
    assert max(by_tag.values()) < 1_000_000


def test_twitter_trending_365_day_table_uses_full_counts():
    rows = parsers.parse_twitter_trending_html(REAL_TRENDING, window="365d")
    by_tag = {row["hashtag"]: row["volume"] for row in rows}
    assert by_tag["#2026YearOfImranKhan"] == 339_000          # printed "339000", not x1000
    assert max(by_tag.values()) < 10_000_000


def test_twitter_trending_30_day_table_is_in_thousands():
    by_tag = {r["hashtag"]: r["volume"] for r in parsers.parse_twitter_trending_html(REAL_TRENDING, window="30d")}
    assert by_tag["#SymbolOfPrideCDF"] == 14_000
