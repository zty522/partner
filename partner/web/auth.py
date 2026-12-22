"""Authentication / Origin / CSRF / session scaffold (M1 / Section 10).

Source of truth for HTTP-side identity.  The ``/login`` endpoint
materialises a session from a Bearer token (issued by the operator);
``/logout`` revokes it.  All other endpoints require a valid session.
"""
from __future__ import annotations

import hmac
import logging
import os
import secrets
from typing import Any

try:
    from flask import request, jsonify, abort, session, current_app
    _HAVE_FLASK = True
except Exception:
    _HAVE_FLASK = False


_log = logging.getLogger("partner.web.auth")


DEFAULT_ALLOWED_ORIGINS: tuple[str, ...] = (
    # Loopback is allowed on any port (the console port can be configured,
    # and the Vite dev server uses 5173).  Wildcards only ever widen the port,
    # never the host.
    "http://127.0.0.1:*",
    "http://localhost:*",
    "http://[::1]:*",
)


def _split_origin(value: str) -> tuple[str, str] | None:
    """``http://host:port`` / ``host:port`` -> ``(host, port)``.

    A missing scheme/port is normalized (80/443 by scheme, ``""`` when the
    origin did not name a scheme); ``*`` is kept as a wildcard port.
    """
    raw = str(value or "").strip().lower().rstrip("/")
    if not raw:
        return None
    scheme = ""
    if "://" in raw:
        scheme, _, raw = raw.partition("://")
    if raw.startswith("["):  # IPv6 literal: [::1]:8765
        host, _, rest = raw.partition("]")
        host = host + "]"
        port = rest.lstrip(":")
    else:
        host, sep, port = raw.partition(":")
        if not sep:
            port = "80" if scheme in ("http", "ws") else (
                "443" if scheme in ("https", "wss") else "")
    host = host.strip()
    if not host:
        return None
    return host, port.strip()


def configured_allowed_origins() -> tuple[str, ...]:
    """Origins from ``PARTNER_WEB_ALLOWED_ORIGINS`` (comma separated) or default."""
    raw = os.environ.get("PARTNER_WEB_ALLOWED_ORIGINS", "").strip()
    if not raw:
        return DEFAULT_ALLOWED_ORIGINS
    values = tuple(value.strip() for value in raw.split(",") if value.strip())
    return values or DEFAULT_ALLOWED_ORIGINS


def origin_allowed(origin: str, allowed: tuple[str, ...] | None = None) -> bool:
    """True when a browser ``Origin`` header matches one allowed entry."""
    parsed = _split_origin(origin)
    if parsed is None:
        return False
    host, port = parsed
    candidates = configured_allowed_origins() if allowed is None else tuple(allowed)
    for item in candidates:
        other = _split_origin(item)
        if other is None:
            continue
        allowed_host, allowed_port = other
        if host != allowed_host:
            continue
        if allowed_port in {"", "*"} or port in {"", allowed_port}:
            return True
    return False


_SECRET_CACHE: str | None = None


def _secret() -> bytes:
    global _SECRET_CACHE
    s = os.environ.get("FLASK_SECRET_KEY") or os.environ.get("PARTNER_WEB_AUTH_SECRET") or ""
    if not s:
        # Bootstrapping only — production deployments MUST set FLASK_SECRET_KEY.
        # Cache the random bootstrap secret so issue_token() and install_auth()
        # agree within one process; otherwise every call mints a fresh secret
        # and a just-issued token can never verify.
        if _SECRET_CACHE is None:
            _SECRET_CACHE = secrets.token_hex(32)
        s = _SECRET_CACHE
    return s.encode("utf-8")


def issue_token(*, subject_id: str, allowed_instances: list[str],
                 display_name: str = "") -> str:
    """Operator-facing token issuer.

    Returns a signed token: ``{subject_id}|{display_name}|{allowed_csv}|{hmac}``.
    """
    allowed_csv = ",".join(sorted(allowed_instances))
    payload = f"{subject_id}|{display_name}|{allowed_csv}".encode("utf-8")
    sig = hmac.new(_secret(), payload, "sha256").hexdigest()[:32]
    return f"{subject_id}|{display_name}|{allowed_csv}|{sig}"


def verify_token(token: str) -> dict | None:
    try:
        subject_id, display_name, allowed_csv, sig = token.split("|", 3)
    except ValueError:
        return None
    payload = f"{subject_id}|{display_name}|{allowed_csv}".encode("utf-8")
    expected = hmac.new(_secret(), payload, "sha256").hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return None
    return {
        "subject_id": subject_id,
        "display_name": display_name or subject_id,
        "allowed_instances": [s.strip() for s in allowed_csv.split(",") if s.strip()],
    }


_WS_SECRET_REL = ("state", "web_secret")


def _persisted_secret(workspace: str) -> str:
    """Return a stable boot secret stored inside the workspace (0600).

    2026-12-22: a random per-process bootstrap secret invalidated every browser
    session on each core restart ("发送消息失败 / 403" after a restart).  Keep it
    in the workspace so a restarted local core keeps existing sessions valid.
    """
    try:
        from pathlib import Path

        ws = Path(str(workspace)).expanduser()
        path = ws.joinpath(*_WS_SECRET_REL)
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if len(value) >= 32:
                return value
        value = secrets.token_hex(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
        tmp.write_text(value, encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
        return value
    except Exception:
        return ""


def install_auth(app: Any) -> None:
    if not _HAVE_FLASK:
        return
    if not (os.environ.get("FLASK_SECRET_KEY") or os.environ.get("PARTNER_WEB_AUTH_SECRET")):
        workspace = str(app.config.get("PARTNER_WORKSPACE") or os.environ.get("PARTNER_WORKSPACE") or "")
        if workspace:
            persisted = _persisted_secret(workspace)
            if persisted:
                os.environ["FLASK_SECRET_KEY"] = persisted
    # Flask's Config pre-populates SECRET_KEY with None, so setdefault()
    # never overwrites it — the session then reports "no secret key was
    # set".  Assign explicitly (and only when unset) instead.
    if not app.config.get("SECRET_KEY"):
        app.config["SECRET_KEY"] = _secret().decode("utf-8")

    @app.before_request
    def _csrf():
        local_auto = os.environ.get("PARTNER_WEB_LOCAL_AUTOLOGIN", "").lower() in {
            "1", "true", "yes", "on"}
        if local_auto and request.remote_addr in {"127.0.0.1", "::1"} and not session.get("subject"):
            session["subject"] = {
                "subject_id": "local-operator", "display_name": "本机管理员",
                "allowed_instances": ["01"],
            }
            session["csrf_token"] = secrets.token_urlsafe(16)
        origin = request.headers.get("Origin", "")
        if origin and not origin_allowed(origin):
            abort(403, description="origin not allowed")
        # CSRF: only non-GET requests must carry a custom header that
        # browser forms cannot forge.
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return None
        token = request.headers.get("X-CSRF", "")
        if not token or token != session.get("csrf_token", ""):
            # Exception: /login carries an operator token via Authorization.
            if request.path == "/login":
                return None
            # Host API clients authenticate with a bearer host token, not a
            # browser session/CSRF pair; its routes enforce their own token.
            if request.path.startswith("/api/host/"):
                return None
            # CUA bridge uses a bridge token, not a browser session/CSRF pair.
            if request.path.startswith("/api/cua/bridge/"):
                return None
            abort(403, description="missing or invalid CSRF token")

    @app.get("/login")
    @app.post("/login")
    def login() -> Any:
        # POST: exchange a Bearer token for a session.
        if request.method == "POST":
            auth = request.headers.get("Authorization", "")
            token = auth[len("Bearer "):] if auth.startswith("Bearer ") else (
                request.json or {}).get("token", "")
            if not token:
                abort(400, description="missing token")
            claims = verify_token(token)
            if not claims:
                abort(401, description="invalid token")
            session["subject"] = claims
            session["csrf_token"] = secrets.token_urlsafe(16)
            return jsonify({"subject": claims, "csrf_token": session["csrf_token"]})
        # GET: redirect to the static frontend login page.
        from flask import redirect
        return redirect("/static/index.html#/login", code=302)

    @app.get("/api/session")
    def current_session() -> Any:
        claims = session.get("subject")
        if not claims:
            abort(401, description="not authenticated")
        from partner.web.backend_info import backend_snapshot

        return jsonify({
            "subject": claims,
            "csrf_token": session.get("csrf_token", ""),
            "backend": backend_snapshot(
                current_app.config.get("PARTNER_WORKSPACE"),
                request_host=request.host,
            ),
        })

    @app.post("/logout")
    def logout() -> Any:
        session.clear()
        return jsonify({"status": "logged_out"})
