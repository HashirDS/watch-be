# Presidential Watch

Operator profile → per-source queries → fetch → strict phrase match → stance → stored keyword
windows → narrative clusters → `/api/president/*` → dashboard (sentiment-fe, “Presidential Watch”).

Nothing in the code names a person or office. **An empty profile means nothing is fetched and
nothing is counted.** That is correct behaviour, not a fault.

## Rules the code follows

- Public, unauthenticated sources only. No logged-in scraping, no cookies, no paid/authenticated X.
- No fabricated data: no seed rows, no demo items, no `random`/faker. Empty renders as empty.
- An item counts only if a profile phrase appears as a whole phrase (after normalisation) in its
  title or body. `matched_phrase_id`, `matched_phrase_text` and `matched_field` are stored on every
  `watch_item`, so every count is auditable through `GET /api/president/items`.
- Stance is a separate field on `watch_item`. `SocialPost.sentiment` is never read or written.
- `throttled`, `error`, `empty` and `skipped` are stored separately in `watch_fetch_log`.
  A throttled run is never shown as “zero items”.

## Sources

Intervals are enforced in code (`interval_s` on each connector in `services/president/connectors/`).

| Source | Status | Interval | Query | Gotchas handled |
|---|---|---|---|---|
| APP search RSS `app.com.pk/?feed=rss2&s=` | verified live 2026-11-24 | 5 min; up to 4 primary EN phrases, 25 s apart (`PRESIDENT_APP_STAGGER_S`) | yes | `s=` is loose word search: for “president” it returned a Ukraine story. The local phrase gate decides. A channel title that is not “Search Results for …” is logged as `error` (search not honoured). Each description is wrapped in a header (“Associated Press Of Pakistan” + title) and a footer (“This post … first appeared on … and owns the property.”); both are cut. |
| APP listing RSS `app.com.pk/feed/` | verified live | 5 min | no | Same wrapper stripping. ETag/If-Modified-Since. |
| GDELT DOC 2.0 artlist | verified live, including a real **HTTP 429** throttle reply | 1 query / 15 min, through the shared `services/gdelt.py` lock (≥6 s between any two GDELT calls, 15 min back-off after 429) | yes: quoted primary EN/roman phrases OR'ed in groups of 5; one group per run | 429 or the “Please limit requests…” text → `throttled`; empty body or bare `{}` → `throttled`; `{"articles": []}` → `empty`; other text → `error`. `seendate` (`YYYYMMDDTHHMMSSZ`) is stored as `published_at` (it is when GDELT saw the article). Optional extra clause: `PRESIDENT_GDELT_EXTRA` (e.g. `sourcecountry:PK`). Urdu-script phrases are not sent. |
| express.pk RSS (Urdu) | verified live | 5 min | no | `pubDate` has a **2-digit year** (`Tue, 24 Nov 26 07:30:53 +0500`); parsed with `email.utils`, never a `%Y` strptime. Offsets vary between `+0500` and `+0000`. Body (`content:encoded`) parsed with BeautifulSoup `html.parser`, which recovers from truncated markup. |
| Radio Pakistan EN `radio.gov.pk/newslist/{1,71,7,51}` | verified live | 10 min; first page + 2 rotating pages (≤3 per run) | no | No RSS. Link text is “Read Detail”; the headline is the card's `h5.card-title`, and the URL slug often differs from the headline. **No per-item time**: the only date is `/{DD-MM-YYYY}/` in the URL, so `published_at` stays NULL (no synthetic hour). The item is placed in time by `first_seen_at`; the URL date is shown as `url_date`. |
| Radio Pakistan UR `urdu.radio.gov.pk/` + `/newslist/{70,54,12,13,1}` | verified live (`/newslist/70`) | 10 min; ≤3 pages per run | no | Urdu titles in `.rightpaneltitle`. One story can appear twice on a page; deduped on URL. Same URL-date rule. |
| Dawn home RSS `dawn.com/feeds/home` | verified live | 5 min (separate from the existing 15-min Dawn collector, which keeps titles only) | no | `content:encoded` is matched as the body, so body-only matches are found (`matched_field = body`). |
| Mastodon tag timeline `mastodon.social/api/v1/timelines/tag/<tag>` | verified live | 5 min; ≤4 tags from phrases marked “tag”, 3 s apart | tag only | HTML content is stripped. Keyed on `url`, not `id`. Bridged accounts (`…@web.brid.gy`) post the article URL itself, so the same article from GDELT/GNews is stored once. |
| GNews search `gnews.io/api/v4/search` | key-gated; one live call made 2026-11-24 with the existing `GNEWS_API_KEY` | 1 request / 15 min | yes: quoted EN phrases OR'ed, ≤200 chars, `country=pk`, `in=title,description,content`, `max=10` | English only (Urdu is not a GNews `lang`). Free-tier content is truncated. No key → `skipped`. 429 or a quota 403 → `throttled`. Keys are redacted from every logged error. |
| YouTube Data API search | key-gated; one live call made 2026-11-24 with the existing `YOUTUBE_API_KEY` | 1 search / 15 min, alternating EN and UR variants | yes: `"a"|"b"`, `type=video`, `order=date`, `publishedAfter` = now−24 h, `regionCode=PK` | Titles and descriptions only (no transcripts). Titles arrive HTML-escaped (`&#39;`). Results are loose (other countries' presidents); the gate rejects them. No key → `skipped`. |

### Unverified: stubs with `enabled=False` (`connectors/unverified.py`)

Each has a `# UNVERIFIED` header saying what failed, and `fetch()` refuses to run even if the
flag is flipped. Enable one only after a live fetch from the Pulseint server succeeds and the
response has been reviewed.

| Candidate | Why not enabled |
|---|---|
| Presidency `president.gov.pk/news` | robots-disallowed to the survey fetcher |
| Bluesky `app.bsky.feed.searchPosts` | 403/502 from every route tried |
| Reddit `search.rss` / `search.json` | blocked; Reddit API terms not reviewed |
| APP Urdu edition feed | no feed URL found |
| Geo Urdu `urdu.geo.tv/rss/1/1` | returns HTML, not RSS |

### Excluded (not built)

ProPakistani `?s=` search (unfiltered “Page Not Found” channel), ARY `?s=` (HTML homepage),
Tribune `feed/home?s=` (ignores `s`), Bing News RSS (zero items), PID `pid.gov.pk` (no feed;
newest news 2023-10-21), **Google News RSS** (robots-disallowed: left as a comment only, needs a
human terms decision; do not work around robots.txt), X/Twitter post search, Facebook/Instagram
posts or comments, WhatsApp. The existing public X volume/rank page is unchanged.

## Pipeline

1. **Fetch** (`connectors/`, `runner.py`): one class per source, common `fetch(profile) -> FetchResult`.
   Retry with backoff on network errors and 5xx only (never on throttling), ETag/If-Modified-Since on
   feeds, dedupe on URL, one `watch_fetch_log` row per run, mirrored into `/api/health/sources`.
2. **Normalise** (`text.py`, shared by gate, stance and keywords): NFC; Arabic presentation forms →
   base letters; ي/ى→ی, ك→ک, ه/ۀ→ہ; strip diacritics and the ezafe kasra (`صدرِ` = `صدر`); remove
   ZWNJ/ZWJ and bidi marks; Arabic-Indic/extended digits → ASCII; casefold Latin. Raw text is kept.
3. **Phrase gate** (`profile.match`): whole-phrase match with script-aware boundaries (a Latin
   phrase may not touch Latin letters/digits; an Urdu phrase may not touch Arabic-script letters).
   Title first, then body. Unmatched items are dropped.
4. **Stance** (`stance.py`): operator cue lexicon, neutral by default, `stance_method = lexicon_v1:<langs>`.
5. **Keywords** (`analytics.py`): script-aware unigrams + bigrams over matched titles, no stemming,
   Urdu never lower-cased, operator stopwords, profile phrases and their tokens dropped. Stored per
   60-minute window in `watch_keyword_window` (the last 48 closed windows are recomputed each pass so
   late items land correctly; older windows stay as stored). Trending: `(c_cur + α)/(c_prev + α)`,
   α = 3; gates `c_cur ≥ 5` and ≥ 3 distinct sources; `low_volume: true` when the window has < 5 items
   or nothing passes.
6. **Narratives**: unigram TF-IDF over matched titles, with IDF taken from the headlines Pulseint
   already stores (`SocialPost`, last 7 days) so same-story headlines resemble each other; centroid
   clustering at cosine ≥ 0.3; a cluster needs ≥ 3 items from ≥ 3 distinct domains/accounts; label =
   top 3 terms; two member items from different domains attached. Fewer than five → fewer.

Times: a bucket uses `published_at` when the source gives one (and it is not in the future),
otherwise `first_seen_at`. The API reports which basis each item used.

## Operator guide

**Profile, phrases and aliases**: dashboard → Presidential Watch → *Watch profile* (strategic role),
or the API:

```
GET  /api/president/profile
POST /api/president/profile   {"office_title": "...", "phrases": [{"phrase": "...", "script": "en|ur|roman",
                               "is_primary": true, "use_as_tag": false}], "concepts": [{"label": "...",
                               "aliases": [{"surface": "...", "script": "en|ur|roman"}]}]}
PUT  /api/president/profile   same body; replaces phrases (and concepts if given) of the active profile
```

- *Query* (`is_primary`) phrases are sent to APP search, GDELT, GNews and YouTube. All phrases gate.
- *Tag* (`use_as_tag`) phrases become Mastodon hashtags (≤ 4).
- Aliases link English, Urdu-script and Roman Urdu forms of one concept (no automatic
  transliteration). Keyword terms that equal an alias get its `concept_id`; clusters treat them as one.

**Stance cues**: `config/stance_cues.en.yml`, `stance_cues.ur.yml`, `stance_cues.roman.yml`. Read on
every scoring pass; no restart. Each file documents its rules. Two guards keep press copy where the
office-holder is the *actor* from being scored as support/against of them:
English: a cue within `subject_guard_window` tokens after the phrase is ignored. Urdu/Roman: a phrase
followed by an agent marker (`نے`, and the ambiguous genitive `کی/کا/کے`) blocks all cues. Remove the
genitive markers if you prefer to accept that ambiguity. Do not tune the lists to force a split.

**Stopwords**: `config/stopwords.en.yml` (incl. news boilerplate), `stopwords.ur.yml`,
`stopwords.roman.yml`. Read on every analytics pass.

**Tuning knobs** (`.env`, see `.env.example`): `PRESIDENT_TREND_*`, `PRESIDENT_CLUSTER_*`,
`PRESIDENT_NARRATIVE_HOURS`, `PRESIDENT_LOW_CONFIDENCE`, `PRESIDENT_APP_STAGGER_S`,
`PRESIDENT_GDELT_EXTRA`, `PRESIDENT_WATCH_ENABLED`.

## API

| Endpoint | Returns |
|---|---|
| `GET /api/president/timeseries?hours=24&bucket=60m` | every bucket (zeros included) with total, per-stance counts, `low_confidence`, time-basis split, `sources_throttled`, `sources_error` |
| `GET /api/president/keywords?window=60m` | `terms` with `count`, `prev_count`, `score`, `direction`, `script`, `concept_id`; `low_volume`; gates |
| `GET /api/president/narratives?hours=24` | ≤ 5 clusters: label, top terms, `member_count`, `distinct_domains`, `member_ids`, two sample items; a note when fewer |
| `GET /api/president/items?start=&end=&term=&ids=&stance=&source=&lang=&field=&phrase_id=&page=&per_page=` | the audit view; every dashboard number reproduces from these rows |
| `GET /api/health/sources` | existing collectors unchanged, plus `last_status`, `last_run_at`, `items_fetched`, `items_matched`, `throttle_count_24h` (watch connectors from `watch_fetch_log`) |

## Database

`migrations/` (Flask-Migrate) manages `social_analysis.db`. `0001_baseline` is the four tables
`create_all()` used to make; an existing database without `alembic_version` is stamped there on start
and upgraded. `0002_presidential_watch` adds the `watch_*` tables and inserts no rows. The `youtube`
and `trends` binds still use `create_all()`.

## Tests and fixtures

`tests/test_president_*.py`. Fixtures in `tests/fixtures/president/` were recorded byte-for-byte
from live fetches by `tests/fixtures/president/record.py` (`--keyed` for GNews/YouTube,
`--gdelt-throttle` for the 429 probe); API keys are redacted from the `.meta.json` files and
`.gitattributes` keeps the bytes unconverted. Re-record rather than edit them.

## Added 2026-11-24: news feeds, robots.txt guard, headline sentiment

### 17 more public news feeds (`connectors/feeds.py`, `NEWS_FEEDS`)

Verified live before wiring: robots.txt allows the feed, HTTP 200, valid RSS with items, newest
item recent. Recorded as fixtures with `record.py --feeds`. Each runs through the same path
(ETag/IMS, retries, fetch log, phrase gate, stance, sentiment).

| Language | Feeds (interval) |
|---|---|
| English | Express Tribune, Geo News, The Nation, Business Recorder, ARY News (10 min); ProPakistani, Daily Times, Pakistan Observer, Minute Mirror, Arab News Pakistan, BBC Asia (15 min); The Diplomat (30 min) |
| Urdu | ARY News Urdu, Aaj News, BBC Urdu, Nawaiwaqt (10 min); Independent Urdu (15 min) |

Probed and **not** added: The News, Dawn News Urdu, Urdu News (newest item months/years old);
Aaj Urdu, VOA Urdu (not RSS); Dunya (1 item); Pakistan Today, The Friday Times, Samaa Urdu (404);
Samaa EN, Hum News EN/UR, Al Jazeera (connection refused/reset from this machine).
Gotcha: Geo and Nawaiwaqt stamp some items in the future (timezone labelling); such items are
timed by `first_seen_at`.

### robots.txt guard

Every feed/HTML connector (`respect_robots = True`) is checked against robots.txt before a run
(cached 24 h per host). A disallow logs the run as `skipped` with the reason. APIs (GDELT, GNews,
YouTube) are documented endpoints and are not checked. `PRESIDENT_RESPECT_ROBOTS=false` turns it
off (tests only).

### Headline sentiment (`watch_item.sentiment`, migration 0003)

How the headline reads: positive / negative / neutral. Separate from stance (support for or against
the office). Method `headline_polarity_v2` (`services/president/sentiment.py`):
whole-word matches against the operator list `config/sentiment_words.yml` (English, Urdu, Roman
Urdu); with no word found, English text falls back to TextBlob only when clearly opinionated
(|polarity| >= 0.3 and subjectivity >= 0.4). The shared scorer used for `SocialPost.sentiment` is
unchanged. v2 exists because, on the first 51 live items, the shared scorer called objective
diplomatic headlines negative (TextBlob scores "foreign" -0.12) and "first"/"new" headlines
positive. Rows on an older method are re-scored by the analytics pass.

Sentiment appears in `/items` (and `?sentiment=` filter), `/timeseries` (`sentiment_totals`, per
bucket) and `/keywords/summary` (per term), so every donut slice traces to item rows.
