"""Server-side authentication: hashed passwords, signed expiring tokens, route guard."""
import os
import secrets
import time
from collections import defaultdict, deque

from flask import Blueprint, current_app, g, jsonify, request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from config import env_bool, env_int
from database.db import db
from database.models import User

auth_bp = Blueprint("auth_bp", __name__)

ROLES = ("field", "tactical", "operational", "strategic")
OPEN_PATHS = {"/api/auth/login", "/api/health"}
# Map geometry is fetched by the map library's web worker, which cannot attach a token.
OPEN_PREFIXES = ("/api/world-monitor/static/",)

MAX_FAILED_ATTEMPTS = 8
FAILED_WINDOW_SECONDS = 300
_failed_attempts = defaultdict(deque)


def auth_required() -> bool:
    return env_bool("AUTH_REQUIRED", True)


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="pulseint-auth")


def issue_token(user: User) -> str:
    return _serializer().dumps({"uid": user.id, "u": user.username, "r": user.role})


def verify_token(token):
    """Returns the token payload, or None when missing / forged / expired."""
    if not token:
        return None
    max_age = env_int("TOKEN_TTL_HOURS", 12) * 3600
    try:
        payload = _serializer().loads(token, max_age=max_age)
    except (SignatureExpired, BadSignature):
        return None
    return payload if isinstance(payload, dict) and payload.get("u") else None


def _bearer_token():
    header = request.headers.get("Authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return None


def ensure_admin_user() -> None:
    """Creates the first account from ADMIN_USERNAME / ADMIN_PASSWORD when no user exists."""
    if User.query.count() > 0:
        return
    username = (os.getenv("ADMIN_USERNAME") or "admin").strip()
    password = os.getenv("ADMIN_PASSWORD") or ""
    if not password:
        print("⚠️ [Auth] No users exist and ADMIN_PASSWORD is not set - nobody can sign in yet.")
        return
    role = os.getenv("ADMIN_ROLE", "strategic")
    db.session.add(User(
        username=username,
        password_hash=generate_password_hash(password),
        role=role if role in ROLES else "strategic",
    ))
    db.session.commit()
    print(f"🔐 [Auth] Created initial account '{username}'.")


def _too_many_failures(client: str) -> bool:
    attempts = _failed_attempts[client]
    cutoff = time.time() - FAILED_WINDOW_SECONDS
    while attempts and attempts[0] < cutoff:
        attempts.popleft()
    return len(attempts) >= MAX_FAILED_ATTEMPTS


def reset_rate_limit() -> None:
    _failed_attempts.clear()


@auth_bp.route("/auth/login", methods=["POST"])
def login():
    client = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown").split(",")[0].strip()
    if _too_many_failures(client):
        return jsonify({"error": "Too many failed attempts. Try again in a few minutes."}), 429

    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not username or not password:
        return jsonify({"error": "Enter both username and password"}), 400

    user = User.query.filter_by(username=username).first()
    if user is None or not check_password_hash(user.password_hash, password):
        _failed_attempts[client].append(time.time())
        return jsonify({"error": "Access Denied: Invalid System Credentials"}), 401

    _failed_attempts.pop(client, None)
    return jsonify({
        "token": issue_token(user),
        "user": {"username": user.username, "role": user.role},
        "expires_in": env_int("TOKEN_TTL_HOURS", 12) * 3600,
    })


@auth_bp.route("/auth/me", methods=["GET"])
def me():
    payload = getattr(g, "auth", None) or {}
    return jsonify({"username": payload.get("u"), "role": payload.get("r")})


def init_auth(app) -> None:
    secret = os.getenv("SECRET_KEY")
    if not secret:
        secret = secrets.token_urlsafe(48)
        print("⚠️ [Auth] SECRET_KEY is not set - using a temporary key (sessions end on restart).")
    app.config["SECRET_KEY"] = secret

    @app.before_request
    def _guard():
        if request.method == "OPTIONS" or not request.path.startswith("/api/"):
            return None
        if request.path in OPEN_PATHS or request.path.startswith(OPEN_PREFIXES):
            return None
        if not auth_required():
            g.auth = {"u": "anonymous", "r": "strategic"}
            return None
        payload = verify_token(_bearer_token())
        if payload is None:
            return jsonify({"error": "Authentication required"}), 401
        g.auth = payload
        return None
