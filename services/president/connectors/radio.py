"""Radio Pakistan list pages (English and Urdu). No RSS exists (/feed is 404).

Items carry no timestamp. The only date is in the URL path /{DD-MM-YYYY}/{slug}, which
is a calendar date with no time, so published_at stays NULL (no synthetic hour) and the
item is placed in time by first_seen_at. url_date() is exposed for display and checks.

The slug is not the headline (it is often the original story's slug), so the title is read
from the card in the DOM next to the link.
"""
import os
import re
import time
from datetime import date
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..text import strip_html
from .base import Connector, FetchResult, Throttled, RawItem, dedupe
from .feeds import _combine, domain_of

_URL_DATE = re.compile(r"/(\d{2})-(\d{2})-(\d{4})/[^/?#]+")
_TITLE_CLASSES = re.compile(r"title", re.I)


def url_date(url):
    """'/24-11-2026/slug' -> date(2026, 11, 24); None when the path has no valid date."""
    match = _URL_DATE.search(url or "")
    if not match:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _title_for(link):
    """Headline for a dated link: card title (EN layout), inner title div (UR layout), link text."""
    card = link.find_parent(class_="card-body")
    if card is not None:
        heading = card.find(class_=_TITLE_CLASSES)
        teaser = card.find(class_="card-text")
        return (
            heading.get_text(" ", strip=True) if heading else "",
            teaser.get_text(" ", strip=True) if teaser else "",
        )
    inner = link.find(class_=_TITLE_CLASSES)
    if inner is not None:
        return inner.get_text(" ", strip=True), ""
    return link.get_text(" ", strip=True), ""


def parse_radio_list(content, page_url, source_name, lang_hint):
    soup = BeautifulSoup(content, "html.parser")
    items = []
    for link in soup.find_all("a", href=_URL_DATE):
        url = urljoin(page_url, link["href"])
        if url_date(url) is None:
            continue
        title, teaser = _title_for(link)
        title = strip_html(title)
        if not title or title.lower() in {"read detail", "read more"}:
            continue
        items.append(RawItem(
            source_name=source_name,
            url=url[:1000],
            title=title,
            body=strip_html(teaser) or None,
            published_at=None,
            source_item_id=None,
            lang_hint=lang_hint,
            domain_or_account=domain_of(url),
        ))
    # A story can appear twice on one page (headline block and teaser block): keep the first.
    return dedupe(items)


class _RadioBase(Connector):
    interval_s = 600
    base = ""
    pages = ()
    lang_hint = None
    max_pages = 3
    respect_robots = True
    origin_country = "Pakistan"

    def __init__(self, page_gap_s=None):
        super().__init__()
        self.page_gap_s = float(os.getenv("PRESIDENT_RADIO_PAGE_GAP_S", "3")) if page_gap_s is None else page_gap_s
        self._cursor = 0

    def robots_urls(self):
        return [self.base + path for path in self.pages[:1]]

    def next_pages(self):
        """At most max_pages per run. The first page is always read; the rest rotate."""
        first, rest = self.pages[0], list(self.pages[1:])
        if not rest:
            return [first]
        take = min(self.max_pages - 1, len(rest))
        chosen = [rest[(self._cursor + offset) % len(rest)] for offset in range(take)]
        self._cursor = (self._cursor + take) % len(rest)
        return [first, *chosen]

    def fetch(self, profile):
        items, statuses, problems, http_status = [], [], [], None
        for index, path in enumerate(self.next_pages()):
            if index:
                time.sleep(self.page_gap_s)
            url = self.base + path
            try:
                response = self.get(url, conditional=True)
                http_status = response.status_code
            except Throttled as error:
                statuses.append("throttled")
                problems.append(f"{path}: throttled")
                continue
            except Exception as error:  # noqa: BLE001
                statuses.append("error")
                problems.append(f"{path}: {error}"[:200])
                continue
            if response.status_code == 304:
                statuses.append("ok")
                continue
            found = parse_radio_list(response.content, url, self.name, self.lang_hint)
            statuses.append("ok" if found else "empty")
            if not found:
                problems.append(f"{path}: no dated news links found (layout change?)")
            items.extend(found)
        return FetchResult(_combine(statuses), http_status, dedupe(items), "; ".join(problems) or None)


class RadioPakistanEn(_RadioBase):
    name = "Radio Pakistan EN"
    base = "https://www.radio.gov.pk"
    pages = ("/newslist/1", "/newslist/71", "/newslist/7", "/newslist/51")
    lang_hint = "en"


class RadioPakistanUr(_RadioBase):
    name = "Radio Pakistan UR"
    base = "https://urdu.radio.gov.pk"
    pages = ("/", "/newslist/70", "/newslist/54", "/newslist/12", "/newslist/13", "/newslist/1")
    lang_hint = "ur"
