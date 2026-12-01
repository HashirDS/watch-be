from textblob import TextBlob

# Compact lexicons so Urdu and Roman Urdu headlines are not scored as English.
NEGATIVE = {
    "احتجاج", "دھرنا", "قتل", "حملہ", "دھماکہ", "ہلاک", "زخمی", "فائرنگ", "فساد",
    "کرپشن", "مہنگائی", "بندش", "مظاہرہ", "تشدد", "دھمکی",
    "protest", "dharna", "mazloom", "zalim", "bandish", "mahaaz", "attack",
    "killed", "blast", "clash", "strike", "shutdown", "inflation", "corruption",
    "firing", "injured", "violence",
}
POSITIVE = {
    "کامیاب", "امن", "ترقی", "خوشحالی", "جیت", "اعزاز", "مدد", "اتفاق", "فتح",
    "kamyab", "aman", "taraqqi", "khushali", "jeet", "madad", "ittefaq",
    "peace", "progress", "relief", "agreement", "victory", "development",
}


def analyze_sentiment(text):
    if not text:
        return "neutral"

    tokens = set()
    lowered = text.lower()
    tokens.update(lowered.split())
    tokens.update(text.split())

    neg = sum(1 for token in tokens if token.strip(".,!?#") in NEGATIVE)
    pos = sum(1 for token in tokens if token.strip(".,!?#") in POSITIVE)
    # Substring match for Urdu tokens that may be attached to punctuation.
    if neg == 0 and pos == 0:
        neg = sum(1 for word in NEGATIVE if word in text or word in lowered)
        pos = sum(1 for word in POSITIVE if word in text or word in lowered)

    if pos > neg:
        return "positive"
    if neg > pos:
        return "negative"

    polarity = TextBlob(text).sentiment.polarity
    if polarity > 0.1:
        return "positive"
    if polarity < -0.1:
        return "negative"
    return "neutral"
