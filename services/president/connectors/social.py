"""Public, unauthenticated social sources: Mastodon tag timelines and Bluesky post search.

Bluesky: api.bsky.app is Bluesky's public AppView. Its robots.txt allows crawling the public
API and uses HTTP 429 for rate limiting. Verified live 2026-11-24 (no login, no key).
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from ..text import strip_html
from .base import MAX_CATCH_UP_H, Connector, FetchResult, Throttled, RawItem, dedupe, offline_hours
from .feeds import _combine


def parse_iso(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def parse_mastodon(payload, source_name):
    """Statuses -> RawItems. Keyed on url (ids differ per instance). HTML content is stripped."""
    items = []
    for post in payload if isinstance(payload, list) else []:
        if post.get("reblog"):
            post = post["reblog"]  # count the original once, under its own url
        url = (post.get("url") or post.get("uri") or "").strip()
        text = strip_html(post.get("content") or "")
        if not url.startswith("http") or not text:
            continue
        account = (post.get("account") or {}).get("acct") or ""
        items.append(RawItem(
            source_name=source_name,
            url=url[:1000],
            title=text[:1000],
            body=None,
            published_at=parse_iso(post.get("created_at")),
            source_item_id=str(post.get("id") or "")[:300] or None,
            lang_hint=post.get("language") or None,
            domain_or_account=account[:200] or "unknown",
            metrics={"likes": post.get("favourites_count"), "shares": post.get("reblogs_count"),
                     "replies": post.get("replies_count")},
        ))
    return dedupe(items)


def bluesky_post_url(uri, handle):
    """at://did:plc:x/app.bsky.feed.post/<rkey> -> https://bsky.app/profile/<handle>/post/<rkey>"""
    rkey = (uri or "").rstrip("/").split("/")[-1]
    return f"https://bsky.app/profile/{handle}/post/{rkey}" if rkey and handle else ""


def parse_bluesky(payload, source_name):
    """searchPosts -> RawItems. Text is the post; a link card's title/description fills in when empty."""
    items = []
    for post in (payload or {}).get("posts") or []:
        record = post.get("record") or {}
        author = post.get("author") or {}
        card = ((post.get("embed") or {}).get("external")) or {}
        text = (record.get("text") or "").strip()
        title = text or strip_html(card.get("title") or "")
        body = strip_html(card.get("description") or "") if card else ""
        if text and card.get("title"):
            body = (strip_html(card.get("title")) + ". " + body).strip(". ")
        url = bluesky_post_url(post.get("uri"), author.get("handle"))
        if not title or not url:
            continue
        langs = record.get("langs") or []
        items.append(RawItem(
            source_name=source_name, url=url[:1000], title=title[:1000], body=body or None,
            published_at=parse_iso(record.get("createdAt")), source_item_id=(post.get("uri") or "")[:300] or None,
            lang_hint=langs[0] if langs else None, domain_or_account=(author.get("handle") or "unknown")[:200],
            metrics={"likes": post.get("likeCount"), "shares": (post.get("repostCount") or 0) + (post.get("quoteCount") or 0),
                     "replies": post.get("replyCount")},
        ))
    return dedupe(items)


class BlueskySearch(Connector):
    """Public post search. Quoted profile phrases (every script), up to 3 per run, rotating."""
    name = "Bluesky search"
    url = "https://api.bsky.app/xrpc/app.bsky.feed.searchPosts"
    interval_s = 600
    max_queries = 3
    respect_robots = True

    def __init__(self, gap_s=None):
        super().__init__()
        self.gap_s = float(os.getenv("PRESIDENT_BLUESKY_GAP_S", "3")) if gap_s is None else gap_s
        self._cursor = 0

    def robots_urls(self):
        return [self.url + "?q=test"]

    def queries(self, profile):
        if profile is None:
            return []
        return [f'"{p.phrase}"' for p in profile.phrases if p.is_primary]

    def fetch(self, profile):
        queries = self.queries(profile)
        if not queries:
            return FetchResult("skipped", error_text="profile has no primary phrase")
        take = [queries[(self._cursor + i) % len(queries)] for i in range(min(self.max_queries, len(queries)))]
        self._cursor = (self._cursor + len(take)) % len(queries)
        items, statuses, problems, http_status = [], [], [], None
        # After downtime, page back (cursor) over the gap, filtered by "since"; else newest page only.
        gap = offline_hours(self.name)
        pages, since = 1, None
        if gap is not None and gap > 1:
            hours = min(MAX_CATCH_UP_H, gap + 1)
            pages = min(5, 1 + int(hours // 12))
            since = (datetime.utcnow() - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for index, q in enumerate(take):
            if index:
                time.sleep(self.gap_s)
            try:
                found, cursor = [], None
                for page in range(pages):
                    params = {"q": q, "limit": 50, "sort": "latest"}
                    if since:
                        params["since"] = since
                    if cursor:
                        params["cursor"] = cursor
                    if page:
                        time.sleep(self.gap_s)
                    response = self.get(self.url, params=params)
                    http_status = response.status_code
                    payload = json.loads(response.content)
                    found += parse_bluesky(payload, self.name)
                    cursor = payload.get("cursor")
                    if not cursor or len(payload.get("posts") or []) < 50:
                        break
            except Throttled:
                statuses.append("throttled")
                problems.append(f"{q}: throttled")
                continue
            except Exception as error:  # noqa: BLE001
                statuses.append("error")
                problems.append(f"{q}: {error}"[:200])
                continue
            statuses.append("ok" if found else "empty")
            items.extend(found)
        return FetchResult(_combine(statuses), http_status, dedupe(items), "; ".join(problems) or None)


class MastodonTags(Connector):
    name = "Mastodon tags"
    url = "https://mastodon.social/api/v1/timelines/tag/{tag}"
    interval_s = 300
    max_tags = 4
    respect_robots = True

    def robots_urls(self):
        return ["https://mastodon.social/api/v1/timelines/tag/pakistan"]

    def __init__(self, tag_gap_s=None):
        super().__init__()
        self.tag_gap_s = float(os.getenv("PRESIDENT_MASTODON_TAG_GAP_S", "3")) if tag_gap_s is None else tag_gap_s

    def queries(self, profile):
        if profile is None:
            return []
        tags = []
        for phrase in profile.tags():
            tag = "".join(ch for ch in phrase.phrase.lstrip("#") if ch.isalnum() or ch == "_")
            if tag and tag.lower() not in {t.lower() for t in tags}:
                tags.append(tag)
        return tags[: self.max_tags]

    def fetch(self, profile):
        tags = self.queries(profile)
        if not tags:
            return FetchResult("skipped", error_text="no profile phrase is marked use_as_tag")
        items, statuses, problems, http_status = [], [], [], None
        for index, tag in enumerate(tags):
            if index:
                time.sleep(self.tag_gap_s)
            try:
                response = self.get(self.url.format(tag=quote(tag)), params={"limit": 40})
                http_status = response.status_code
                found = parse_mastodon(json.loads(response.content), self.name)
            except Throttled:
                statuses.append("throttled")
                problems.append(f"#{tag}: throttled")
                continue
            except Exception as error:  # noqa: BLE001
                statuses.append("error")
                problems.append(f"#{tag}: {error}"[:200])
                continue
            statuses.append("ok" if found else "empty")
            items.extend(found)
        return FetchResult(_combine(statuses), http_status, dedupe(items), "; ".join(problems) or None)
