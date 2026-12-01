# backend/database/models.py
from datetime import datetime

from .db import db

# ... your other models (SocialPost, TrendingTrend) ...
class SentimentSnapshot(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)
    positive = db.Column(db.Integer, default=0)
    neutral = db.Column(db.Integer, default=0)
    negative = db.Column(db.Integer, default=0)
    
class SocialPost(db.Model):
    __tablename__ = 'social_posts'
    
    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(50), nullable=False)
    text = db.Column(db.Text, nullable=False)
    sentiment = db.Column(db.String(20))
    topic = db.Column(db.String(100))
    hashtag = db.Column(db.String(200))
    city = db.Column(db.String(100))  # <--- MUST HAVE THIS FOR THE MAP
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

class TrendingTrend(db.Model):
    __tablename__ = 'trending_trends'
    __bind_key__ = 'trends'
    
    id = db.Column(db.Integer, primary_key=True)
    topic = db.Column(db.String(100), unique=True)
    count = db.Column(db.Integer, default=1)
    speed = db.Column(db.String(20), default='FAST')
    last_updated = db.Column(db.DateTime, onupdate=datetime.utcnow)


class YouTubeNews(db.Model):
    __tablename__ = 'youtube_news_windows'
    __bind_key__ = 'youtube'

    id = db.Column(db.Integer, primary_key=True)
    window_index = db.Column(db.Integer, nullable=False, default=1, index=True)
    captured_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    title = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text)
    published_at = db.Column(db.DateTime)
    url = db.Column(db.String(255), nullable=False, index=True)
    source = db.Column(db.String(50), default='YouTube Video')

class User(db.Model):
    """Dashboard account. Passwords are stored only as salted hashes."""
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='field')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


class TrendPoint(db.Model):
    """One observation of a topic from one source. Powers minute/hour timelines."""
    __tablename__ = 'trend_points'
    __bind_key__ = 'trends'

    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(40), nullable=False, index=True)
    topic = db.Column(db.String(200), nullable=False, index=True)
    volume = db.Column(db.Integer, default=0)
    rank = db.Column(db.Integer, default=0)
    link = db.Column(db.String(500))
    captured_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)


class TrendRank(db.Model):
    __bind_key__ = "trends"
    id = db.Column(db.Integer, primary_key=True)
    window_index = db.Column(db.Integer, default=1)
    captured_at = db.Column(db.DateTime)
    hashtag = db.Column(db.String(200))
    rank = db.Column(db.Integer)
    card_index = db.Column(db.Integer) # Represents the specific Card (1, 3, 5, etc.)


class DashboardState(db.Model):
    """JSON blob for spike alerts and live hashtags that must survive a restart."""
    __tablename__ = "dashboard_state"

    key = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.Text, nullable=False, default="{}")


# --------------------------------------------------------------------------
# Presidential Watch. Created by migrations/ (Flask-Migrate), not create_all.
# None of these tables change SocialPost.sentiment; stance is its own field.
# --------------------------------------------------------------------------

class WatchProfile(db.Model):
    """One row per watch. Every phrase comes from the operator, never from code."""
    __tablename__ = "watch_profile"

    id = db.Column(db.Integer, primary_key=True)
    office_title = db.Column(db.String(200), nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class WatchPhrase(db.Model):
    __tablename__ = "watch_phrase"

    id = db.Column(db.Integer, primary_key=True)
    profile_id = db.Column(db.Integer, db.ForeignKey("watch_profile.id", ondelete="CASCADE"), nullable=False, index=True)
    phrase = db.Column(db.String(200), nullable=False)
    script = db.Column(db.String(8), nullable=False)  # en | ur | roman
    phrase_norm = db.Column(db.String(200), nullable=False, index=True)
    is_primary = db.Column(db.Boolean, nullable=False, default=False)
    use_as_tag = db.Column(db.Boolean, nullable=False, default=False)


class WatchConcept(db.Model):
    """Groups surface forms (English, Urdu script, roman Urdu) of one idea."""
    __tablename__ = "watch_concept"

    id = db.Column(db.Integer, primary_key=True)
    label = db.Column(db.String(120), nullable=False)


class WatchAlias(db.Model):
    __tablename__ = "watch_alias"

    id = db.Column(db.Integer, primary_key=True)
    concept_id = db.Column(db.Integer, db.ForeignKey("watch_concept.id", ondelete="CASCADE"), nullable=False, index=True)
    surface = db.Column(db.String(120), nullable=False)
    script = db.Column(db.String(8), nullable=False)
    surface_norm = db.Column(db.String(120), nullable=False, index=True)


class WatchItem(db.Model):
    """A fetched item that passed the phrase gate. Unmatched items are never stored."""
    __tablename__ = "watch_item"

    id = db.Column(db.Integer, primary_key=True)
    source_name = db.Column(db.String(60), nullable=False, index=True)
    source_item_id = db.Column(db.String(300))
    url = db.Column(db.String(1000), nullable=False, unique=True)
    title_raw = db.Column(db.Text, nullable=False)
    title_norm = db.Column(db.Text, nullable=False)
    body_raw = db.Column(db.Text)
    lang = db.Column(db.String(8), nullable=False, index=True)
    published_at = db.Column(db.DateTime, index=True)
    first_seen_at = db.Column(db.DateTime, nullable=False, index=True)
    matched_phrase_id = db.Column(db.Integer, db.ForeignKey("watch_phrase.id", ondelete="SET NULL"))
    matched_phrase_text = db.Column(db.String(200), nullable=False)  # kept if the phrase is later deleted
    matched_field = db.Column(db.String(8), nullable=False)  # title | body
    stance = db.Column(db.String(10), nullable=False, index=True)
    stance_confidence = db.Column(db.Float, nullable=False, default=0.0)
    stance_method = db.Column(db.String(30), nullable=False)
    # Headline polarity (positive/negative/neutral), the same scorer the main product uses for
    # SocialPost.sentiment. Separate from stance: it says how the headline reads, not who it backs.
    sentiment = db.Column(db.String(10), index=True)
    sentiment_method = db.Column(db.String(30))
    # Tone toward the office-holder: mockery / criticism / praise / neutral (NULL = not classified).
    tone = db.Column(db.String(12), index=True)
    tone_method = db.Column(db.String(40))
    tone_reason = db.Column(db.String(200))
    mockery_cues = db.Column(db.String(200))  # "" = checked, no cue; NULL = not checked yet
    # Public engagement as the platform reports it (social sources only); NULL = not given.
    likes = db.Column(db.Integer)
    shares = db.Column(db.Integer)
    replies = db.Column(db.Integer)
    views = db.Column(db.Integer)
    metrics_at = db.Column(db.DateTime)
    # Country of the publishing outlet; NULL for social platforms or when not known.
    origin_country = db.Column(db.String(40), index=True)
    domain_or_account = db.Column(db.String(200), nullable=False)
    cluster_id = db.Column(db.Integer, db.ForeignKey("watch_cluster.id", ondelete="SET NULL"))


class WatchKeywordWindow(db.Model):
    __tablename__ = "watch_keyword_window"
    __table_args__ = (db.UniqueConstraint("window_start", "term_norm", name="uq_watch_kw_window_term"),)

    id = db.Column(db.Integer, primary_key=True)
    window_start = db.Column(db.DateTime, nullable=False, index=True)
    window_end = db.Column(db.DateTime, nullable=False)
    term = db.Column(db.String(160), nullable=False)
    term_norm = db.Column(db.String(160), nullable=False)
    script = db.Column(db.String(8), nullable=False)
    count = db.Column(db.Integer, nullable=False)
    distinct_sources = db.Column(db.Integer, nullable=False)
    concept_id = db.Column(db.Integer, db.ForeignKey("watch_concept.id", ondelete="SET NULL"))


class WatchCluster(db.Model):
    __tablename__ = "watch_cluster"

    id = db.Column(db.Integer, primary_key=True)
    window_start = db.Column(db.DateTime, nullable=False, index=True)
    window_end = db.Column(db.DateTime, nullable=False)
    label = db.Column(db.String(200), nullable=False)
    top_terms = db.Column(db.JSON, nullable=False)
    member_count = db.Column(db.Integer, nullable=False)
    distinct_domains = db.Column(db.Integer, nullable=False)


class WatchFetchLog(db.Model):
    """One row per fetch attempt. throttled, error, empty and skipped stay distinct."""
    __tablename__ = "watch_fetch_log"

    id = db.Column(db.Integer, primary_key=True)
    source_name = db.Column(db.String(60), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False, index=True)
    finished_at = db.Column(db.DateTime)
    status = db.Column(db.String(10), nullable=False)  # ok | throttled | error | empty | skipped
    http_status = db.Column(db.Integer)
    items_fetched = db.Column(db.Integer, nullable=False, default=0)
    items_matched = db.Column(db.Integer, nullable=False, default=0)
    error_text = db.Column(db.Text)
