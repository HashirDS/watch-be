"""Connector registry for the Presidential Watch (brief section 3, verified sources only)."""
from .base import Connector, FetchResult, RawItem
from .feeds import AppFeed, AppSearch, DawnHome, ExpressUrdu, news_feed_connectors
from .gdelt import GdeltDoc
from .keyed import GNewsSearch, YouTubeSearch
from .radio import RadioPakistanEn, RadioPakistanUr
from .social import BlueskySearch, MastodonTags
from .unverified import UNVERIFIED


def build_connectors():
    """Fresh instances; each keeps its own ETag cache and rotation cursor."""
    return [
        AppSearch(), AppFeed(), GdeltDoc(), ExpressUrdu(), RadioPakistanEn(), RadioPakistanUr(),
        DawnHome(), MastodonTags(), BlueskySearch(), GNewsSearch(), YouTubeSearch(),
        *news_feed_connectors(),
        *(cls() for cls in UNVERIFIED),
    ]


__all__ = ["Connector", "FetchResult", "RawItem", "build_connectors"]
