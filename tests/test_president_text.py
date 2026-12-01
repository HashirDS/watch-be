"""Stage 2 normalisation rules and Stage 3 boundary logic. One test per rule."""
from services.president.text import find_phrase, normalise, script_of, strip_html


# ---- Stage 2: one rule per test --------------------------------------------------

def test_nfc_composes_decomposed_latin():
    assert normalise("Café") == normalise("Café")


def test_arabic_yeh_and_alef_maksura_become_urdu_yeh():
    # صدر مملکت typed with Arabic yeh (U+064A) vs Urdu yeh (U+06CC)
    assert normalise("ملكي") == normalise("ملکی")
    assert normalise("على") == normalise("علی")


def test_arabic_kaf_becomes_keheh():
    assert normalise("پاكستان") == normalise("پاکستان")


def test_arabic_heh_becomes_heh_goal():
    assert normalise("که") == normalise("کہ")  # کہ


def test_ezafe_kasra_is_stripped():
    assert normalise("صدرِ مملکت") == normalise("صدر مملکت")


def test_heh_with_hamza_ezafe_folds_to_heh():
    assert normalise("ملۀ") == normalise("ملہ")


def test_other_diacritics_and_tatweel_are_stripped():
    assert normalise("صَدْر") == "صدر"
    assert normalise("صـــدر") == "صدر"


def test_zwnj_and_zwj_are_removed():
    assert normalise("صدر‌مملکت") == normalise("صدرمملکت")
    assert normalise("صدر‍مملکت") == normalise("صدرمملکت")


def test_arabic_indic_and_extended_digits_become_ascii():
    assert normalise("٢٠٢٦") == "2026"
    assert normalise("۲۰۲۶") == "2026"


def test_latin_is_casefolded_and_urdu_is_untouched():
    assert normalise("PRESIDENT") == "president"
    assert normalise("صدر") == "صدر"


def test_presentation_forms_fold_to_base_letters():
    # U+FEB3 U+FEAA U+FEAE = initial seen, final dal, isolated reh (old PDF-to-text output)
    assert normalise("ﺳﺪﺮ") == normalise("سدر")


def test_whitespace_and_nbsp_collapse():
    assert normalise("  a  b\n c ") == "a b c"


def test_html_entities_are_decoded():
    assert normalise("Q&amp;A") == "q&a"


# ---- Stage 3: script-aware boundaries --------------------------------------------

def test_latin_phrase_needs_latin_boundaries():
    assert find_phrase(normalise("the president of pakistan said"), normalise("President of Pakistan"))
    assert find_phrase(normalise("President of Pakistan's visit"), normalise("President of Pakistan"))
    assert not find_phrase(normalise("presidential election"), normalise("president"))


def test_near_miss_does_not_match():
    # One extra letter turns the country into the adjective: must not count.
    assert not find_phrase(normalise("President of Pakistani club"), normalise("President of Pakistan"))


def test_urdu_phrase_needs_arabic_script_boundaries():
    assert find_phrase(normalise("صدرِ مملکت نے کہا"), normalise("صدر مملکت"))
    assert not find_phrase(normalise("صدری بازار"), normalise("صدر"))


def test_urdu_phrase_next_to_latin_or_punctuation_is_a_boundary():
    assert find_phrase(normalise("PM اور صدر، ملاقات"), normalise("صدر"))
    assert find_phrase(normalise("(صدر)"), normalise("صدر"))


def test_second_occurrence_is_found_when_first_is_inside_a_word():
    assert find_phrase(normalise("presidential note: president arrives"), normalise("president"))


def test_script_detection():
    assert script_of("صدر مملکت") == "ur"
    assert script_of("President") == "en"
    assert script_of("2026 !!") == "und"


def test_strip_html_recovers_from_truncated_markup():
    assert strip_html("<p>صدر <b>مملکت") == "صدر مملکت"
