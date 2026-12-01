"""Stage 4 stance scoring. Real headlines come from the recorded fixtures; the rest are
minimal sentences that exercise one rule each (they are test inputs, never stored data)."""
from pathlib import Path

import pytest

from services.president import stance as stance_mod
from services.president.stance import load_lexicon, stance_for
from services.president.text import normalise


def score(text, phrase, lang="en", field="title", body=""):
    return stance_for(normalise(text), normalise(body), field, normalise(phrase), lang)


# ---- real recorded headlines --------------------------------------------------------

def test_real_app_greeting_headline_is_neutral():
    result = score("President Zardari extends greetings to Sikh community on Baba Guru Nanak Dev Ji’s birth anniversary",
                   "President Zardari")
    assert result.stance == "neutral" and result.cues == ()


def test_real_radio_urdu_greeting_by_the_office_is_not_support():
    # «... کی ... مبارکباد»: the President and PM congratulate the Sikh community.
    result = score("صدر اور وزیراعظم کی بابا گورونانک کے جنم دن پر سکھ برادری کو مبارکباد", "صدر اور وزیراعظم", "ur")
    assert result.stance == "neutral"
    assert result.cues == ("subject-agent",)


# ---- one rule per test -----------------------------------------------------------------

def test_no_cue_defaults_to_neutral_with_zero_confidence():
    result = score("President Zardari meets delegation", "President Zardari")
    assert (result.stance, result.confidence) == ("neutral", 0.0)
    assert result.method == "lexicon_v1:en+roman"


def test_cue_before_the_phrase_counts():
    result = score("Opposition criticised President Zardari over ordinance", "President Zardari")
    assert result.stance == "against" and result.confidence == 0.5


def test_cue_right_after_the_phrase_is_the_subjects_own_action():
    result = score("President Zardari lauds efforts of rescue teams", "President Zardari")
    assert result.stance == "neutral" and result.cues == ()


def test_negated_cue_is_dropped_not_flipped():
    result = score("Party did not criticise President Zardari", "President Zardari")
    assert result.stance == "neutral" and result.cues == ()


def test_distancing_halves_weight_and_falls_below_threshold():
    result = score("Lawmakers reportedly criticised President Zardari", "President Zardari")
    assert result.stance == "neutral" and result.confidence == pytest.approx(0.333, abs=0.001)


def test_mixed_cues_cancel_to_neutral():
    result = score("Some praised, others criticised President Zardari", "President Zardari")
    assert result.stance == "neutral"


def test_urdu_criticism_of_the_office_is_against():
    result = score("اپوزیشن کی صدر مملکت پر تنقید", "صدر مملکت", "ur")
    assert result.stance == "against" and result.method == "lexicon_v1:ur"


def test_urdu_negation_after_the_cue_is_respected():
    result = score("اپوزیشن نے صدر مملکت پر تنقید نہیں کی", "صدر مملکت", "ur")
    assert result.stance == "neutral"


def test_urdu_ergative_agent_marker_blocks_cues():
    result = score("صدر مملکت نے دہشت گردی کی مذمت کی", "صدر مملکت", "ur")
    assert result.stance == "neutral" and result.cues == ("subject-agent",)


def test_body_match_reads_only_sentences_with_the_phrase():
    body = "Critics praised the budget. President Zardari met envoys. Others criticised the delay."
    result = score("Envoys arrive in capital", "President Zardari", field="body", body=body)
    assert result.stance == "neutral" and result.cues == ()


def test_lexicon_is_read_from_operator_yaml_on_each_call(tmp_path, monkeypatch):
    (tmp_path / "stance_cues.en.yml").write_text("threshold: 0.5\nsupport: [welcomed]\nagainst: []\n", encoding="utf-8")
    monkeypatch.setattr(stance_mod, "CONFIG_DIR", Path(tmp_path))
    assert score("Crowd welcomed President Zardari", "President Zardari").stance == "support"
    (tmp_path / "stance_cues.en.yml").write_text("support: []\nagainst: []\n", encoding="utf-8")
    assert score("Crowd welcomed President Zardari", "President Zardari").stance == "neutral"


def test_missing_lexicon_files_mean_everything_is_neutral(tmp_path, monkeypatch):
    monkeypatch.setattr(stance_mod, "CONFIG_DIR", Path(tmp_path))
    assert load_lexicon("en").support == []
    assert score("Opposition criticised President Zardari", "President Zardari").stance == "neutral"


def test_shipped_cue_files_name_no_person_or_office():
    for lang in ("en", "ur", "roman"):
        lex = load_lexicon("ur" if lang == "ur" else "en")
        for cue in lex.support + lex.against:
            assert "president" not in cue and "zardari" not in cue and "صدر" not in cue
