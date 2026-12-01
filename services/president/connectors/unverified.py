"""Candidate sources that have NOT been verified. All are enabled=False.

Do not enable one until a live fetch from the Pulseint server succeeds and the response
has been reviewed. Each fetch() refuses to run, so enabling the flag alone does nothing.
"""
from .base import Connector, FetchResult


class _Unverified(Connector):
    enabled = False
    reason = ""

    def fetch(self, profile):
        return FetchResult("skipped", error_text=f"UNVERIFIED: {self.reason}")


# UNVERIFIED: president.gov.pk/news is disallowed by robots.txt for the survey fetcher.
# English and Urdu titles exist on the page. Needs a robots/terms decision before any fetch.
class PresidencyNews(_Unverified):
    name = "Presidency news (unverified)"
    reason = "president.gov.pk/news is robots-disallowed to our fetcher"


# Bluesky search is now a real connector (social.BlueskySearch): api.bsky.app answered live on
# 2026-11-24; public.api.bsky.app still returns 403.


# UNVERIFIED: reddit search.rss / search.json are blocked for our fetcher, and Reddit's API
# terms need review before any search use. The existing r/pakistan hot feed is unaffected.
class RedditSearch(_Unverified):
    name = "Reddit search (unverified)"
    reason = "search.rss/search.json blocked; Reddit API terms not reviewed"


# UNVERIFIED: no APP Urdu edition feed URL was found.
class AppUrdu(_Unverified):
    name = "APP Urdu (unverified)"
    reason = "no APP Urdu edition feed URL found"


# UNVERIFIED: urdu.geo.tv/rss/1/1 returns HTML, not RSS.
class GeoUrdu(_Unverified):
    name = "Geo Urdu (unverified)"
    reason = "urdu.geo.tv/rss/1/1 returns HTML, not RSS"


# NOT BUILT: Google News RSS (EN and UR) is disallowed to automated fetchers by robots.txt.
# Needs a human terms decision. Do not add it and do not work around robots.txt.
# class GoogleNewsRss(Connector): ...

UNVERIFIED = (PresidencyNews, RedditSearch, AppUrdu, GeoUrdu)
