from flask import Blueprint, request, jsonify
from database.models import db, SocialPost, TrendingTrend
from datetime import datetime, timedelta
from sqlalchemy import and_

reports_bp = Blueprint('reports', __name__)

@reports_bp.route('/generate-report', methods=['POST'])
def generate_report():
    filters = request.get_json(silent=True)
    if not isinstance(filters, dict):
        return jsonify({"status": "error", "error": "Send report filters as a JSON object."}), 400
    
    # Extract Filters
    start_date_str = filters.get('startDate') 
    end_date_str = filters.get('endDate')
    sentiment_filter = filters.get('sentiment') 
    source_filter = filters.get('source') 
    
    query = SocialPost.query

    # 1. Date Filtering (Using created_at as per your model)
    if start_date_str and end_date_str:
        try:
            start_date = datetime.strptime(start_date_str, '%Y-%m-%d')
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d') + timedelta(days=1)
            query = query.filter(SocialPost.created_at.between(start_date, end_date))
        except ValueError:
            pass # Handle invalid date format if necessary

    # 2. Sentiment Filtering
    if sentiment_filter and sentiment_filter != 'all':
        query = query.filter(SocialPost.sentiment == sentiment_filter)

    # 3. Source Filtering (Your model uses 'source', frontend uses 'platform')
    if source_filter and source_filter != 'all':
        query = query.filter(SocialPost.source == source_filter)

    # Order by created_at instead of timestamp
    results = query.order_by(SocialPost.created_at.desc()).all()

    # Format the data for the UI
    report_data = []
    for post in results:
        report_data.append({
            "id": post.id,
            "content": post.text,  # Changed from post.content to post.text
            "sentiment": post.sentiment,
            "platform": post.source, # Changed from post.platform to post.source
            "timestamp": post.created_at.strftime('%Y-%m-%d %H:%M') if post.created_at else "N/A",
            "city": post.city if hasattr(post, 'city') else "N/A"
        })

    return jsonify({
        "status": "success",
        "count": len(report_data),
        "data": report_data,
        "summary": {
            "total": len(report_data),
            "positive": sum(1 for p in report_data if p['sentiment'] == 'positive'),
            "negative": sum(1 for p in report_data if p['sentiment'] == 'negative'),
            "neutral": sum(1 for p in report_data if p['sentiment'] == 'neutral'),
        }
    })