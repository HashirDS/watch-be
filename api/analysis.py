import base64
import json
import os

from flask import Blueprint, jsonify, request

analysis_bp = Blueprint('analysis', __name__)

MAX_TEXT_CHARS = 12_000
MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}

SYSTEM_PROMPT = """
Return ONLY a JSON object:
{
  "situation": "Title",
  "severity": "low|moderate|elevated|critical",
  "escalationScore": 0-100,
  "summary": "3 sentence summary",
  "keyPoints": ["point 1", "point 2"],
  "recommendations": ["rec 1", "rec 2"]
}
"""

VISION_MODELS = [
    "meta-llama/llama-4-maverick-17b-128e-instruct",
    "meta-llama/llama-4-scout-17b-16e-instruct",
]
TEXT_MODEL = "llama-3.3-70b-versatile"


def _usable_key(name: str):
    value = (os.getenv(name) or "").strip()
    if not value or value.lower().startswith("your_"):
        return None
    return value


def _groq_client():
    key = _usable_key("GROQ_API_KEY")
    if not key:
        return None
    from groq import Groq
    return Groq(api_key=key)


def _gemini_image(image_data: bytes, mime_type: str):
    key = _usable_key("GEMINI_API_KEY")
    if not key:
        return None
    import google.generativeai as genai
    genai.configure(api_key=key)
    model = genai.GenerativeModel('gemini-2.0-flash')
    response = model.generate_content([SYSTEM_PROMPT, {"mime_type": mime_type, "data": image_data}])
    clean_json = response.text.replace('```json', '').replace('```', '').strip()
    return json.loads(clean_json)


@analysis_bp.route('/analyze-situation', methods=['POST'])
def analyze_situation():
    body = request.get_json(silent=True) or {}
    raw_text = (request.form.get('text') or body.get('text') or '').strip()
    image_file = request.files.get('file')

    if not raw_text and not image_file:
        return jsonify({"error": "Provide text or an image to analyze."}), 400
    if len(raw_text) > MAX_TEXT_CHARS:
        return jsonify({"error": f"Text is too long (max {MAX_TEXT_CHARS} characters)."}), 413

    groq_client = _groq_client()
    if groq_client is None and not _usable_key("GEMINI_API_KEY"):
        return jsonify({
            "error": "AI analysis is not configured. Set GROQ_API_KEY in the backend .env file."
        }), 503

    try:
        if image_file:
            mime_type = (image_file.mimetype or "").lower()
            if mime_type not in ALLOWED_IMAGE_TYPES:
                return jsonify({"error": "Unsupported image type. Use JPEG, PNG, WEBP or GIF."}), 415
            image_data = image_file.read(MAX_IMAGE_BYTES + 1)
            if len(image_data) > MAX_IMAGE_BYTES:
                return jsonify({"error": "Image is too large (max 8 MB)."}), 413
            base64_image = base64.b64encode(image_data).decode('utf-8')

            if groq_client is not None:
                for model_id in VISION_MODELS:
                    try:
                        completion = groq_client.chat.completions.create(
                            model=model_id,
                            messages=[{
                                "role": "user",
                                "content": [
                                    {"type": "text", "text": SYSTEM_PROMPT + ("\n" + raw_text if raw_text else "")},
                                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{base64_image}"}},
                                ],
                            }],
                            response_format={"type": "json_object"},
                        )
                        return jsonify(json.loads(completion.choices[0].message.content))
                    except Exception as e:
                        print(f"⚠️ {model_id} failed: {str(e)}")
                        continue

            fallback = _gemini_image(image_data, mime_type)
            if fallback is not None:
                return jsonify(fallback)
            return jsonify({"error": "All Vision models offline."}), 503

        if groq_client is None:
            return jsonify({"error": "Text analysis needs GROQ_API_KEY in the backend .env file."}), 503
        completion = groq_client.chat.completions.create(
            model=TEXT_MODEL,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": raw_text}],
            response_format={"type": "json_object"},
        )
        return jsonify(json.loads(completion.choices[0].message.content))

    except Exception as e:
        print(f"❌ Analysis Error: {str(e)}")
        return jsonify({"error": "The AI provider could not complete this request. Try again shortly."}), 502
