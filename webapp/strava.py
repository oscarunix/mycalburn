import asyncio
import hashlib
import hmac
import json
import logging
import os
import time
from datetime import datetime
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from google.cloud import firestore

from mycalburn_agents.tools import _get_db, is_allenamento_simile
from webapp.auth import _b64_decode, _b64_encode, get_session_secret
from webapp.telegram import (
    get_telegram_allowed_user_ids,
    is_telegram_configured,
    send_telegram_message,
)

logger = logging.getLogger(__name__)

STRAVA_OAUTH_AUTHORIZE_URL = "https://www.strava.com/oauth/authorize"
STRAVA_OAUTH_TOKEN_URL = "https://www.strava.com/oauth/token"
STRAVA_API_BASE = "https://www.strava.com/api/v3"
STRAVA_TOKEN_COLLECTION = "integrations"
STRAVA_TOKEN_DOC_ID = "strava"

SPORT_TYPE_MAP: dict[str, str] = {
    "virtualride": "bici indoor",
    "ride": "bici",
    "gravelride": "bici",
    "mountainbikeride": "bici",
    "ebikeride": "bici",
    "run": "corsa",
    "trailrun": "corsa",
    "virtualrun": "corsa",
    "hike": "escursione montagna",
    "walk": "camminata",
    "weighttraining": "pesi",
    "workout": "allenamento funzionale",
    "crossfit": "allenamento funzionale",
    "swim": "nuoto",
}


def get_strava_client_id() -> str:
    """Restituisce il Client ID dell'app Strava configurato in ambiente."""
    return os.getenv("STRAVA_CLIENT_ID", "").strip()


def get_strava_client_secret() -> str:
    """Restituisce il Client Secret dell'app Strava configurato in ambiente."""
    return os.getenv("STRAVA_CLIENT_SECRET", "").strip()


def get_strava_verify_token() -> str:
    """Restituisce il verify token usato per la challenge webhook Strava."""
    return os.getenv("STRAVA_VERIFY_TOKEN", "").strip()


def is_strava_configured() -> bool:
    """Indica se Client ID e Client Secret Strava sono configurati."""
    return bool(get_strava_client_id() and get_strava_client_secret())


def verify_strava_webhook_token(token: Optional[str]) -> bool:
    """Verifica hub.verify_token inviato da Strava durante la sottoscrizione webhook."""
    expected = get_strava_verify_token()
    if not expected:
        return False
    return hmac.compare_digest(token or "", expected)


def create_oauth_state(email: str, ttl_seconds: int = 600) -> str:
    """Genera un parametro state firmato HMAC-SHA256 per il flusso OAuth Strava."""
    payload = {
        "email": email,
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


def verify_oauth_state(state: str) -> Optional[str]:
    """Verifica firma e scadenza dello state OAuth Strava; restituisce l'email o None."""
    if not state or "." not in state:
        return None
    encoded_payload, encoded_sig = state.split(".", 1)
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
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    email = str(payload.get("email") or "").strip()
    return email or None


def build_authorize_url(redirect_uri: str, state: str) -> str:
    """Costruisce l'URL di autorizzazione OAuth2 Strava con scope activity:read_all."""
    params = urlencode(
        {
            "client_id": get_strava_client_id(),
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "approval_prompt": "auto",
            "scope": "activity:read_all",
            "state": state,
        }
    )
    return f"{STRAVA_OAUTH_AUTHORIZE_URL}?{params}"


def load_strava_tokens() -> Optional[dict[str, Any]]:
    """Carica i token OAuth Strava salvati su Firestore (integrations/strava)."""
    snap = _get_db().collection(STRAVA_TOKEN_COLLECTION).document(STRAVA_TOKEN_DOC_ID).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    return data if data.get("refresh_token") else None


def save_strava_tokens(token_data: dict[str, Any]) -> dict[str, Any]:
    """Salva o aggiorna i token OAuth Strava su Firestore."""
    athlete = token_data.get("athlete") or {}
    athlete_id = token_data.get("athlete_id") or athlete.get("id")
    first = str(athlete.get("firstname") or "").strip()
    last = str(athlete.get("lastname") or "").strip()
    athlete_name = str(token_data.get("athlete_name") or f"{first} {last}".strip()).strip()

    record = {
        "athlete_id": int(athlete_id) if athlete_id is not None else None,
        "athlete_name": athlete_name,
        "access_token": str(token_data.get("access_token") or ""),
        "refresh_token": str(token_data.get("refresh_token") or ""),
        "expires_at": int(token_data.get("expires_at") or 0),
        "updated_at": firestore.SERVER_TIMESTAMP,
    }
    _get_db().collection(STRAVA_TOKEN_COLLECTION).document(STRAVA_TOKEN_DOC_ID).set(
        record, merge=True
    )
    return {k: v for k, v in record.items() if k != "updated_at"}


def delete_strava_tokens() -> None:
    """Rimuove i token Strava da Firestore disconnettendo l'account."""
    _get_db().collection(STRAVA_TOKEN_COLLECTION).document(STRAVA_TOKEN_DOC_ID).delete()


async def exchange_code_for_tokens(code: str) -> dict[str, Any]:
    """Scambia l'authorization code OAuth2 Strava con access e refresh token."""
    payload = {
        "client_id": get_strava_client_id(),
        "client_secret": get_strava_client_secret(),
        "code": code,
        "grant_type": "authorization_code",
    }
    async with httpx.AsyncClient(timeout=15.0) as http_client:
        response = await http_client.post(STRAVA_OAUTH_TOKEN_URL, data=payload)
        response.raise_for_status()
        data = response.json()
    return await asyncio.to_thread(save_strava_tokens, data)


async def get_valid_access_token() -> tuple[str, Optional[int]]:
    """Restituisce un access token Strava valido, eseguendo refresh se prossimo alla scadenza."""
    stored = await asyncio.to_thread(load_strava_tokens)
    if not stored:
        raise RuntimeError("Account Strava non connesso.")

    athlete_id = stored.get("athlete_id")
    expires_at = int(stored.get("expires_at") or 0)
    access_token = str(stored.get("access_token") or "")

    if access_token and expires_at > int(time.time()) + 120:
        return access_token, int(athlete_id) if athlete_id is not None else None

    payload = {
        "client_id": get_strava_client_id(),
        "client_secret": get_strava_client_secret(),
        "grant_type": "refresh_token",
        "refresh_token": stored["refresh_token"],
    }
    async with httpx.AsyncClient(timeout=15.0) as http_client:
        response = await http_client.post(STRAVA_OAUTH_TOKEN_URL, data=payload)
        response.raise_for_status()
        refreshed = response.json()

    # Strava può ruotare il refresh_token: persistiamo subito preservando athlete_id/name.
    refreshed.setdefault("athlete_id", athlete_id)
    refreshed.setdefault("athlete_name", stored.get("athlete_name", ""))
    saved = await asyncio.to_thread(save_strava_tokens, refreshed)
    return saved["access_token"], saved.get("athlete_id")


def _normalize_sport_type(activity: dict[str, Any]) -> str:
    raw_sport = str(activity.get("sport_type") or activity.get("type") or "").strip()
    key = raw_sport.lower().replace("_", "").replace(" ", "")
    if key in {"ride", "gravelride", "mountainbikeride", "ebikeride"} and activity.get("trainer"):
        return "bici indoor"
    if key in SPORT_TYPE_MAP:
        return SPORT_TYPE_MAP[key]
    return raw_sport.lower() or "allenamento"


def map_strava_activity_to_workout(activity: dict[str, Any]) -> dict[str, Any]:
    """Converte un'attività Strava API v3 nel formato della collezione Firestore 'allenamenti'."""
    activity_id = int(activity["id"])
    raw_date = str(activity.get("start_date_local") or activity.get("start_date") or "")
    data_iso = raw_date[:10] if len(raw_date) >= 10 else datetime.now().strftime("%Y-%m-%d")

    seconds = activity.get("moving_time") or activity.get("elapsed_time") or 60
    durata_min = max(1, min(1440, round(float(seconds) / 60.0)))

    calories = activity.get("calories")
    kilojoules = activity.get("kilojoules")
    calorie_stimate: Optional[int] = None
    if isinstance(calories, (int, float)) and calories > 0:
        calorie_stimate = int(round(calories))
    elif isinstance(kilojoules, (int, float)) and kilojoules > 0:
        calorie_stimate = int(round(kilojoules))
    if calorie_stimate is not None and (calorie_stimate < 1 or calorie_stimate > 10000):
        calorie_stimate = None

    note_parts: list[str] = []
    name = str(activity.get("name") or "").strip()
    if name:
        note_parts.append(name)

    distance_m = activity.get("distance")
    if isinstance(distance_m, (int, float)) and distance_m >= 100:
        note_parts.append(f"{distance_m / 1000:.1f} km")

    elev_m = activity.get("total_elevation_gain")
    if isinstance(elev_m, (int, float)) and elev_m >= 10:
        note_parts.append(f"+{int(round(elev_m))} m")

    avg_watts = activity.get("average_watts")
    if isinstance(avg_watts, (int, float)) and avg_watts > 0:
        note_parts.append(f"{int(round(avg_watts))} W")

    avg_hr = activity.get("average_heartrate")
    if isinstance(avg_hr, (int, float)) and avg_hr > 0:
        note_parts.append(f"{int(round(avg_hr))} bpm")

    note_parts.append("[Strava]")
    note = " · ".join(note_parts)

    return {
        "data": data_iso,
        "tipo": _normalize_sport_type(activity),
        "durata_min": durata_min,
        "calorie_stimate": calorie_stimate,
        "note": note,
        "source": "strava",
        "strava_activity_id": activity_id,
    }


def upsert_strava_workout(workout: dict[str, Any]) -> tuple[str, bool]:
    """Inserisce o aggiorna su Firestore in modo idempotente rimuovendo eventuali duplicati manuali."""
    doc_id = f"strava_{workout['strava_activity_id']}"
    col = _get_db().collection("allenamenti")
    doc_ref = col.document(doc_id)
    is_new = not doc_ref.get().exists
    payload = dict(workout)
    if is_new:
        payload["created_at"] = firestore.SERVER_TIMESTAMP
    doc_ref.set(payload, merge=True)

    if hasattr(col, "where"):
        for doc in col.where("data", "==", workout["data"]).stream():
            if doc.id == doc_id:
                continue
            existing = doc.to_dict()
            if (
                isinstance(existing, dict)
                and existing.get("source") != "strava"
                and is_allenamento_simile(
                    existing,
                    str(workout["tipo"]),
                    int(workout["durata_min"]),
                    workout.get("calorie_stimate"),
                )
            ):
                col.document(doc.id).delete()
                logger.info(
                    "Rimosso allenamento manuale duplicato id=%s sostituito da %s",
                    doc.id,
                    doc_id,
                )

    return doc_id, is_new


def delete_strava_workout(activity_id: int) -> bool:
    """Elimina da Firestore l'allenamento associato a strava_activity_id."""
    doc_id = f"strava_{int(activity_id)}"
    doc_ref = _get_db().collection("allenamenti").document(doc_id)
    if not doc_ref.get().exists:
        return False
    doc_ref.delete()
    return True


async def fetch_strava_activity(activity_id: int, access_token: str) -> dict[str, Any]:
    """Recupera il dettaglio completo di un'attività Strava (incluse kcal)."""
    url = f"{STRAVA_API_BASE}/activities/{int(activity_id)}"
    async with httpx.AsyncClient(timeout=15.0) as http_client:
        response = await http_client.get(
            url,
            headers={"Authorization": f"Bearer {access_token}"},
        )
        response.raise_for_status()
        return response.json()


async def sync_recent_activities(limit: int = 5) -> dict[str, Any]:
    """Sincronizza manualmente le ultime attività Strava mancanti su Firestore."""
    safe_limit = max(1, min(15, int(limit)))
    access_token, _ = await get_valid_access_token()
    url = f"{STRAVA_API_BASE}/athlete/activities"
    async with httpx.AsyncClient(timeout=15.0) as http_client:
        response = await http_client.get(
            url,
            params={"per_page": safe_limit},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        response.raise_for_status()
        activities = response.json()

    if not isinstance(activities, list):
        return {"status": "success", "imported": 0, "skipped": 0, "total_checked": 0}

    imported = 0
    skipped = 0
    for summary in activities:
        if not isinstance(summary, dict) or summary.get("id") is None:
            continue
        activity_id = int(summary["id"])
        doc_id = f"strava_{activity_id}"
        exists = await asyncio.to_thread(
            lambda d_id=doc_id: _get_db().collection("allenamenti").document(d_id).get().exists
        )
        if exists:
            skipped += 1
            continue
        detail = await fetch_strava_activity(activity_id, access_token)
        workout = map_strava_activity_to_workout(detail)
        await asyncio.to_thread(upsert_strava_workout, workout)
        imported += 1

    return {
        "status": "success",
        "imported": imported,
        "skipped": skipped,
        "total_checked": len(activities),
    }


async def notify_telegram_strava_workout(workout: dict[str, Any]) -> None:
    """Invia una notifica riepilogativa su Telegram quando arriva un nuovo allenamento Strava."""
    if not is_telegram_configured():
        return
    allowed_ids = get_telegram_allowed_user_ids()
    if not allowed_ids:
        return

    kcal_txt = f" · {workout['calorie_stimate']} kcal" if workout.get("calorie_stimate") else ""
    today_iso = datetime.now().strftime("%Y-%m-%d")
    hydration_hint = (
        "\nTarget idratazione di oggi aggiornato a ~3,0 L."
        if workout.get("data") == today_iso
        else ""
    )
    msg = (
        f"Allenamento importato da Suunto/Strava:\n"
        f"• {workout['tipo']} ({workout['durata_min']} min{kcal_txt})\n"
        f"• Data: {workout['data']}\n"
        f"• Dettagli: {workout['note']}"
        f"{hydration_hint}"
    )
    for uid in allowed_ids:
        try:
            await send_telegram_message(uid, msg)
        except Exception as exc:
            logger.warning("Notifica Telegram Strava fallita (%s): %s", type(exc).__name__, exc)


async def process_strava_webhook_event(event: dict[str, Any]) -> dict[str, Any]:
    """Elabora un evento webhook Strava (create/update/delete) in modo idempotente."""
    if event.get("object_type") != "activity":
        return {"status": "ignored", "reason": "non_activity"}

    aspect_type = str(event.get("aspect_type") or "")
    object_id = event.get("object_id")
    owner_id = event.get("owner_id")
    if object_id is None:
        return {"status": "ignored", "reason": "missing_object_id"}

    stored = await asyncio.to_thread(load_strava_tokens)
    if not stored or stored.get("athlete_id") != owner_id:
        logger.warning("Evento webhook Strava ignorato: owner_id=%s non corrisponde", owner_id)
        return {"status": "ignored", "reason": "unknown_owner"}

    activity_id = int(object_id)
    if aspect_type == "delete":
        deleted = await asyncio.to_thread(delete_strava_workout, activity_id)
        logger.info("Attività Strava eliminata: id=%s deleted=%s", activity_id, deleted)
        return {"status": "deleted", "activity_id": activity_id}

    if aspect_type not in {"create", "update"}:
        return {"status": "ignored", "reason": f"unsupported_aspect:{aspect_type}"}

    access_token, _ = await get_valid_access_token()
    detail = await fetch_strava_activity(activity_id, access_token)
    workout = map_strava_activity_to_workout(detail)
    _, is_new = await asyncio.to_thread(upsert_strava_workout, workout)
    logger.info(
        "Attività Strava sincronizzata: id=%s tipo=%s created=%s",
        activity_id,
        workout["tipo"],
        is_new,
    )
    if is_new:
        await notify_telegram_strava_workout(workout)
    return {"status": "ok", "activity_id": activity_id, "created": is_new}
