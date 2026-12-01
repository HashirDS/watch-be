"""Shared normalisation and script-aware phrase matching (Stage 2 and Stage 3).

The same normalise() feeds the phrase gate, the stance cues and the keyword counts,
so a phrase that matches in one place matches in all of them.
"""
import html
import re
import unicodedata

# Arabic-script letters used by Urdu (base block + supplement + extended-A).
ARABIC_LETTER = "ء-غف-يٮ-ۓەۮ-ۿݐ-ݿࢠ-ࢴ"
_ARABIC_LETTER_RE = re.compile(f"[{ARABIC_LETTER}]")

# Arabic code points that have an Urdu form. Urdu text from some CMSs arrives with these.
_ARABIC_TO_URDU = str.maketrans({
    "ي": "ی",  # ي Arabic yeh        -> ی Farsi/Urdu yeh
    "ى": "ی",  # ى alef maksura      -> ی
    "ك": "ک",  # ك Arabic kaf        -> ک keheh
    "ه": "ہ",  # ه Arabic heh        -> ہ heh goal
    "ۀ": "ہ",  # ۀ heh + ezafe hamza -> ہ (the ezafe is dropped, like the kasra)
})

# Harakat incl. kasra (the written ezafe in صدرِ), superscript alef, Quranic marks, tatweel.
_DIACRITICS = re.compile("[ً-ٰٟۖ-ۭ࣓-ࣿـ]")
_JOINERS = re.compile("[‌‍‎‏⁠﻿]")  # ZWNJ, ZWJ, LRM, RLM, WJ, BOM
_SPACES = re.compile("[\\s ​  ]+")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PRESENTATION_FORMS = re.compile("[ﭐ-﷿ﹰ-﻿]+")
_APOSTROPHES = str.maketrans({"’": "'", "‘": "'", "ʼ": "'"})


def normalise(text):
    """Return the matching form of text. Raw text is stored separately by callers.

    Rules (each covered by tests/test_president_text.py):
      NFC; Arabic presentation forms -> base letters; ي/ى→ی, ك→ک, ه/ۀ→ہ;
      strip diacritics and the ezafe kasra; remove ZWNJ/ZWJ and bidi marks;
      Arabic-Indic and extended digits -> ASCII; casefold Latin; collapse whitespace.
    Urdu letters are never case-changed (casefold leaves them alone).
    """
    if not text:
        return ""
    value = html.unescape(str(text))
    value = unicodedata.normalize("NFC", value)
    value = _PRESENTATION_FORMS.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)), value)
    value = value.translate(_ARABIC_TO_URDU)
    value = _DIACRITICS.sub("", value)
    value = _JOINERS.sub("", value)
    value = value.translate(_DIGITS).translate(_APOSTROPHES)
    value = value.casefold()
    return _SPACES.sub(" ", value).strip()


def _is_latin_word_char(char):
    return char.isascii() and char.isalnum()


def _is_arabic_letter(char):
    return bool(_ARABIC_LETTER_RE.match(char))


def _same_word(edge_char, neighbour):
    """True when neighbour would continue the word that edge_char belongs to."""
    if not neighbour:
        return False
    if _is_latin_word_char(edge_char):
        return _is_latin_word_char(neighbour)
    if _is_arabic_letter(edge_char):
        return _is_arabic_letter(neighbour)
    return False


def find_phrase(norm_text, norm_phrase):
    """Whole-phrase search on already normalised strings.

    Boundaries are script-aware: a Latin phrase may not touch another Latin letter or
    digit, an Urdu phrase may not touch another Arabic-script letter. "president" does
    not match inside "presidential"; "صدر" does not match inside "صدری".
    """
    if not norm_text or not norm_phrase:
        return False
    start = norm_text.find(norm_phrase)
    while start != -1:
        end = start + len(norm_phrase)
        before = norm_text[start - 1] if start > 0 else ""
        after = norm_text[end] if end < len(norm_text) else ""
        if not _same_word(norm_phrase[0], before) and not _same_word(norm_phrase[-1], after):
            return True
        start = norm_text.find(norm_phrase, start + 1)
    return False


def script_of(text):
    """'ur' when Arabic-script letters dominate, 'en' when Latin does, else 'und'.

    Roman Urdu is written in Latin letters, so script alone cannot tell it from English.
    """
    urdu = sum(1 for char in text or "" if _is_arabic_letter(char))
    latin = sum(1 for char in text or "" if char.isascii() and char.isalpha())
    if urdu == 0 and latin == 0:
        return "und"
    return "ur" if urdu >= latin else "en"


_TAGS = re.compile(r"<[^>]+>")


def strip_html(value):
    """Visible text from an HTML fragment. Tolerates truncated markup (express.pk bodies)."""
    if not value:
        return ""
    from bs4 import BeautifulSoup  # html.parser recovers from unclosed tags

    try:
        text = BeautifulSoup(value, "html.parser").get_text(" ", strip=True)
    except Exception:  # noqa: BLE001 - fall back to a tag strip on badly broken input
        text = _TAGS.sub(" ", value)
    text = unicodedata.normalize("NFC", html.unescape(text))
    return _SPACES.sub(" ", text).strip()
