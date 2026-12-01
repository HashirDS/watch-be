"""Operator profile access and the item-level phrase gate.

An empty or inactive profile yields no phrases, so every connector sends no query and
every item fails the gate. That is the intended behaviour, not an error.
"""
from dataclasses import dataclass

from database.db import db
from database.models import WatchAlias, WatchConcept, WatchPhrase, WatchProfile

from .text import find_phrase, normalise

SCRIPTS = ("en", "ur", "roman")


@dataclass(frozen=True)
class Phrase:
    id: int
    phrase: str
    phrase_norm: str
    script: str
    is_primary: bool
    use_as_tag: bool


@dataclass(frozen=True)
class Profile:
    id: int
    office_title: str
    phrases: tuple

    def primary(self, script=None):
        return [p for p in self.phrases if p.is_primary and (script is None or p.script == script)]

    def tags(self):
        return [p for p in self.phrases if p.use_as_tag]


def active_profile():
    """The newest active profile, or None. Never invents one."""
    row = WatchProfile.query.filter_by(active=True).order_by(WatchProfile.id.desc()).first()
    if row is None:
        return None
    phrases = (
        WatchPhrase.query.filter_by(profile_id=row.id)
        .order_by(WatchPhrase.is_primary.desc(), WatchPhrase.id.asc())
        .all()
    )
    return Profile(
        id=row.id,
        office_title=row.office_title,
        phrases=tuple(
            Phrase(p.id, p.phrase, p.phrase_norm, p.script, bool(p.is_primary), bool(p.use_as_tag))
            for p in phrases
            if p.phrase_norm
        ),
    )


def gate_order(phrases):
    """Primary phrases first, then longer (more specific) phrases. Deterministic."""
    return sorted(phrases, key=lambda p: (not p.is_primary, -len(p.phrase_norm), p.id))


def match(title_norm, body_norm, phrases):
    """Return (Phrase, 'title'|'body') for the first phrase found, or None.

    The title is checked for every phrase before the body is considered, so a title
    match always wins and matched_field reflects the strongest evidence.
    """
    ordered = gate_order(phrases)
    for phrase in ordered:
        if find_phrase(title_norm, phrase.phrase_norm):
            return phrase, "title"
    if body_norm:
        for phrase in ordered:
            if find_phrase(body_norm, phrase.phrase_norm):
                return phrase, "body"
    return None


# ---------------------------------------------------------------- operator CRUD

def _clean_script(value):
    value = (value or "").strip().lower()
    if value not in SCRIPTS:
        raise ValueError(f"script must be one of {', '.join(SCRIPTS)}")
    return value


def serialise(profile_row):
    if profile_row is None:
        return None
    phrases = WatchPhrase.query.filter_by(profile_id=profile_row.id).order_by(WatchPhrase.id).all()
    return {
        "id": profile_row.id,
        "office_title": profile_row.office_title,
        "active": bool(profile_row.active),
        "created_at": profile_row.created_at.isoformat() + "Z",
        "phrases": [
            {
                "id": p.id, "phrase": p.phrase, "script": p.script, "phrase_norm": p.phrase_norm,
                "is_primary": bool(p.is_primary), "use_as_tag": bool(p.use_as_tag),
            }
            for p in phrases
        ],
    }


def serialise_concepts():
    concepts = WatchConcept.query.order_by(WatchConcept.id).all()
    aliases = WatchAlias.query.order_by(WatchAlias.id).all()
    by_concept = {}
    for alias in aliases:
        by_concept.setdefault(alias.concept_id, []).append(
            {"id": alias.id, "surface": alias.surface, "script": alias.script, "surface_norm": alias.surface_norm}
        )
    return [{"id": c.id, "label": c.label, "aliases": by_concept.get(c.id, [])} for c in concepts]


def save_profile(payload, profile_id=None):
    """Create (profile_id None) or replace a profile's title, active flag and phrases.

    Phrases are replaced as a set; items keep matched_phrase_text if a phrase is removed.
    """
    title = (payload.get("office_title") or "").strip()
    if not title:
        raise ValueError("office_title is required")
    phrases = payload.get("phrases") or []
    if not isinstance(phrases, list):
        raise ValueError("phrases must be a list")
    cleaned = []
    seen = set()
    for raw in phrases:
        text = (raw.get("phrase") or "").strip() if isinstance(raw, dict) else ""
        if not text:
            raise ValueError("every phrase needs text")
        norm = normalise(text)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        cleaned.append(WatchPhrase(
            phrase=text[:200], script=_clean_script(raw.get("script")), phrase_norm=norm[:200],
            is_primary=bool(raw.get("is_primary")), use_as_tag=bool(raw.get("use_as_tag")),
        ))
    if profile_id is None:
        row = WatchProfile(office_title=title[:200], active=bool(payload.get("active", True)))
        db.session.add(row)
        db.session.flush()
    else:
        row = db.session.get(WatchProfile, profile_id)
        if row is None:
            raise LookupError("profile not found")
        row.office_title = title[:200]
        if "active" in payload:
            row.active = bool(payload["active"])
        WatchPhrase.query.filter_by(profile_id=row.id).delete(synchronize_session=False)
    for phrase in cleaned:
        phrase.profile_id = row.id
        db.session.add(phrase)
    if row.active:
        # One active watch at a time keeps "the" profile unambiguous.
        WatchProfile.query.filter(WatchProfile.id != row.id).update({"active": False})
    db.session.commit()
    return row


def save_concepts(concepts):
    """Replace all concepts and aliases. Each alias links one surface form to a concept."""
    if not isinstance(concepts, list):
        raise ValueError("concepts must be a list")
    rows = []
    for concept in concepts:
        label = (concept.get("label") or "").strip() if isinstance(concept, dict) else ""
        if not label:
            raise ValueError("every concept needs a label")
        aliases = []
        for alias in concept.get("aliases") or []:
            surface = (alias.get("surface") or "").strip() if isinstance(alias, dict) else ""
            if not surface:
                raise ValueError("every alias needs a surface form")
            aliases.append((surface[:120], _clean_script(alias.get("script")), normalise(surface)[:120]))
        rows.append((label[:120], aliases))
    from database.models import WatchKeywordWindow

    WatchKeywordWindow.query.update({"concept_id": None})
    WatchAlias.query.delete()
    WatchConcept.query.delete()
    for label, aliases in rows:
        concept = WatchConcept(label=label)
        db.session.add(concept)
        db.session.flush()
        for surface, script, norm in aliases:
            db.session.add(WatchAlias(concept_id=concept.id, surface=surface, script=script, surface_norm=norm))
    db.session.commit()


def concept_index():
    """surface_norm -> concept_id, for tagging keyword terms."""
    return {a.surface_norm: a.concept_id for a in WatchAlias.query.all()}
