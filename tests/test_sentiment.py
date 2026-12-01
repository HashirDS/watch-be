from services.sentiment import analyze_sentiment


def test_urdu_and_roman_urdu_keep_three_labels():
    assert analyze_sentiment("لاہور میں احتجاج اور فائرنگ") == "negative"
    assert analyze_sentiment("dharna and shutdown in karachi") == "negative"
    assert analyze_sentiment("امن اور ترقی کا اعلان") == "positive"
    assert analyze_sentiment("kamyab talkh and ittefaq") == "positive"
    assert analyze_sentiment("today in islamabad") == "neutral"
    assert analyze_sentiment("") == "neutral"
