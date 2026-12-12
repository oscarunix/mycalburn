import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Optional

from fastapi import HTTPException, Request, status
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

SESSION_COOKIE_NAME = "mycalburn_session"
_FALLBACK_SESSION_SECRET = secrets.token_urlsafe(32)

DEV_USER = {
    "email": "dev@local.mycalburn",
    "name": "Local Dev",
    "picture": "",
    "sub": "local-dev",
}


def get_google_client_id() -> str:
    """Restituisce il Google OAuth Client ID configurato nelle variabili d'ambiente."""
    return os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()


def get_allowed_emails() -> set[str]:
    """Restituisce il set di email autorizzate (in minuscolo), vuoto se aperto."""
    raw = os.getenv("ALLOWED_EMAILS", "")
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def is_dev_bypass_enabled() -> bool:
    """Consente bypass auth solo in locale esplicito e senza Client ID configurato."""
    return (
        os.getenv("AUTH_DEV_BYPASS", "false").strip().lower() == "true"
        and not get_google_client_id()
    )


def get_session_secret() -> bytes:
    """Restituisce il segreto HMAC per i cookie di sessione."""
    secret = os.getenv("SESSION_SECRET", "").strip() or _FALLBACK_SESSION_SECRET
    return secret.encode("utf-8")


def _b64_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def create_session_token(user: dict, ttl_seconds: int = 86400 * 7) -> str:
    """Genera un token firmato HMAC-SHA256 con scadenza per il cookie di sessione."""
    payload = {
        "email": user["email"],
        "name": user.get("name", user["email"]),
        "picture": user.get("picture", ""),
        "sub": user.get("sub", user["email"]),
        "exp": int(time.time()) + ttl_seconds,
    }
    encoded_payload = _b64_encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    signature = hmac.new(
        get_session_secret(),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_b64_encode(signature)}"


def verify_session_token(token: str) -> Optional[dict]:
    """Verifica firma HMAC e scadenza del token di sessione; restituisce il payload o None."""
    if not token or "." not in token:
        return None
    encoded_payload, encoded_sig = token.split(".", 1)
    expected_sig = hmac.new(
        get_session_secret(),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    try:
        provided_sig = _b64_decode(encoded_sig)
    except Exception:
        return None
    if not hmac.compare_digest(expected_sig, provided_sig):
        return None
    try:
        payload = json.loads(_b64_decode(encoded_payload).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("exp", 0) < time.time():
        return None
    if not payload.get("email"):
        return None
    return {
        "email": payload["email"],
        "name": payload.get("name", payload["email"]),
        "picture": payload.get("picture", ""),
        "sub": payload.get("sub", payload["email"]),
    }


def verify_google_id_token(credential: str) -> dict:
    """Verifica un Google ID Token rilasciato da Google Identity Services e applica l'allowlist."""
    client_id = get_google_client_id()
    if not client_id:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="GOOGLE_OAUTH_CLIENT_ID non configurato sul server.",
        )
    if not credential or not credential.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Credential Google mancante.",
        )

    try:
        info = id_token.verify_oauth2_token(
            credential,
            google_requests.Request(),
            client_id,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token Google non valido: {exc}",
        ) from exc

    if not info.get("email_verified"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email Google non verificata.",
        )

    email = str(info.get("email", "")).strip().lower()
    if not email:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email assente nel token Google.",
        )

    allowed = get_allowed_emails()
    if allowed and email not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Accesso negato per {email}.",
        )

    return {
        "email": email,
        "name": info.get("name") or email,
        "picture": info.get("picture") or "",
        "sub": info.get("sub") or email,
    }


def get_optional_user(request: Request) -> Optional[dict]:
    """Restituisce l'utente autenticato dal cookie di sessione (o bypass locale esplicito)."""
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if token:
        user = verify_session_token(token)
        if user is not None:
            return user
    if is_dev_bypass_enabled():
        return dict(DEV_USER)
    return None


def get_current_user(request: Request) -> dict:
    """Dependency FastAPI che richiede un utente autenticato."""
    user = get_optional_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticazione richiesta.",
        )
    return user
