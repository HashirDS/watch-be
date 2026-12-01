import re
from textblob import TextBlob

def analyze_sentiment_lite(text):
    """Cleans text and returns Positive, Negative, or Neutral."""
    if not text:
        return "Neutral"
    
    # Remove URLs, mentions (@), and hashtags (#) for cleaner NLP
    clean_text = ' '.join(re.sub(r"(@[A-Za-z0-9]+)|([^0-9A-Za-z \t])|(\w+:\/\/\S+)", " ", text).split())
    
    analysis = TextBlob(clean_text)
    
    # Polarity is -1 to 1. We use 0.1 as the threshold.
    if analysis.sentiment.polarity > 0.1:
        return "Positive"
    elif analysis.sentiment.polarity < -0.1:
        return "Negative"
    else:
        return "Neutral"