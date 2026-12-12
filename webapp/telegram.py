from collections import deque
from datetime import datetime
import hmac
import logging
import os
from typing import Any, Optional

import httpx

from mycalburn_agents.tools import DIET_WRITE_TOOLS, invalida_cache_dieta
from webapp.agent_client import AgentEngineClient

logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"
TELEGRAM_MAX_MESSAGE_LENGTH = 4000
MAX_DEDUP_UPDATES = 200
MAX_SESSION_TURNS = int(os.getenv("MAX_SESSION_TURNS", "12"))

_chat_sessions: dict[int, dict[str, Any]] = {}
_processed_update_ids: set[int] = set()
_processed_update_order: deque[int] = deque()


def get_telegram_bot_token() -> str:
    """Restituisce il token BotFather configurato in ambiente."""
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def get_telegram_webhook_secret() -> str:
    """Restituisce il secret opzionale X-Telegram-Bot-Api-Secret-Token."""
    return os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()


def get_telegram_allowed_user_ids() -> set[int]:
    """Restituisce gli ID utente Telegram autorizzati (fail-closed se vuoto)."""
    raw = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
    allowed: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        try:
            allowed.add(int(cleaned))
        except ValueError:
            logger.warning("ID Telegram non valido ignorato in TELEGRAM_ALLOWED_USER_IDS: %s", cleaned)
    return allowed


def get_telegram_user_email() -> str:
    """Restituisce l'email utente usata su Vertex AI Agent Engine per la chat Telegram."""
    configured = os.getenv("TELEGRAM_DEFAULT_USER_EMAIL", "").strip().lower()
    if configured:
        return configured
    allowed_emails = [
        item.strip().lower()
        for item in os.getenv("ALLOWED_EMAILS", "").split(",")
        if item.strip()
    ]
    if allowed_emails:
        return allowed_emails[0]
    return ""


def is_telegram_configured() -> bool:
    """Indica se il token del bot Telegram è configurato."""
    return bool(get_telegram_bot_token())


def verify_telegram_secret(header_token: Optional[str]) -> bool:
    """Verifica l'header X-Telegram-Bot-Api-Secret-Token se configurato."""
    expected = get_telegram_webhook_secret()
    if not expected:
        return True
    return hmac.compare_digest(header_token or "", expected)


def is_telegram_user_allowed(user_id: Optional[int]) -> bool:
    """Controlla che il mittente appartenga alla allowlist TELEGRAM_ALLOWED_USER_IDS."""
    if user_id is None:
        return False
    allowed = get_telegram_allowed_user_ids()
    if not allowed:
        return False
    return user_id in allowed


def _get_active_session_id(chat_id: int, today_iso: str) -> Optional[str]:
    """Restituisce l'eventuale sessione attiva del giorno se non ha superato il limite turni."""
    entry = _chat_sessions.get(chat_id)
    if not isinstance(entry, dict):
        _chat_sessions.pop(chat_id, None)
        return None
    if entry.get("date") != today_iso or int(entry.get("turns") or 0) >= MAX_SESSION_TURNS:
        _chat_sessions.pop(chat_id, None)
        return None
    session_id = entry.get("session_id")
    return str(session_id) if session_id else None


def reset_chat_session(chat_id: int) -> None:
    """Azzera la sessione Vertex AI memorizzata per una chat Telegram."""
    _chat_sessions.pop(chat_id, None)


def clear_all_sessions() -> None:
    """Svuota tutte le associazioni chat -> sessione e dedup update (utile nei test)."""
    _chat_sessions.clear()
    _processed_update_ids.clear()
    _processed_update_order.clear()


def _mark_and_check_duplicate(update_id: Any) -> bool:
    """Registra update_id e restituisce True se era già stato elaborato."""
    if not isinstance(update_id, int):
        return False
    if update_id in _processed_update_ids:
        return True
    _processed_update_ids.add(update_id)
    _processed_update_order.append(update_id)
    while len(_processed_update_order) > MAX_DEDUP_UPDATES:
        oldest = _processed_update_order.popleft()
        _processed_update_ids.discard(oldest)
    return False


def split_telegram_message(text: str, max_len: int = TELEGRAM_MAX_MESSAGE_LENGTH) -> list[str]:
    """Suddivide un testo lungo in chunk sicuri sotto il limite Telegram (4096 caratteri)."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_len:
        return [cleaned]

    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_len:
        split_at = remaining.rfind("\n", 0, max_len + 1)
        if split_at <= 0:
            split_at = remaining.rfind(" ", 0, max_len + 1)
        if split_at <= 0:
            split_at = max_len
        chunk = remaining[:split_at].rstrip()
        if not chunk:
            chunk = remaining[:max_len]
            split_at = max_len
        chunks.append(chunk)
        remaining = remaining[split_at:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


async def send_telegram_chat_action(chat_id: int, action: str = "typing") -> None:
    """Invia un indicatore di stato (es. typing) senza propagare errori di rete."""
    token = get_telegram_bot_token()
    if not token:
        return
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendChatAction"
    try:
        async with httpx.AsyncClient(timeout=15.0) as http_client:
            response = await http_client.post(url, json={"chat_id": chat_id, "action": action})
            if response.status_code >= 400:
                logger.warning("sendChatAction fallito (%s): %s", response.status_code, response.text)
    except Exception as exc:
        logger.warning("Errore sendChatAction Telegram (%s): %s", type(exc).__name__, exc)


async def send_telegram_message(chat_id: int, text: str) -> None:
    """Invia un messaggio su Telegram gestendo automaticamente lo split multi-chunk."""
    token = get_telegram_bot_token()
    if not token:
        return
    chunks = split_telegram_message(text)
    if not chunks:
        return
    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    try:
        async with httpx.AsyncClient(timeout=15.0) as http_client:
            for chunk in chunks:
                response = await http_client.post(
                    url,
                    json={"chat_id": chat_id, "text": chunk},
                )
                if response.status_code >= 400:
                    logger.warning("sendMessage fallito (%s): %s", response.status_code, response.text)
    except Exception as exc:
        logger.warning("Errore sendMessage Telegram (%s): %s", type(exc).__name__, exc)


def _normalize_command(text: str) -> str:
    first_token = text.strip().split()[0].lower()
    if "@" in first_token:
        first_token = first_token.split("@", 1)[0]
    return first_token


async def process_telegram_update(update: dict[str, Any], client: AgentEngineClient) -> dict[str, Any]:
    """Elabora un update Telegram autorizzato inoltrandolo all'orchestratore Vertex AI."""
    update_id = update.get("update_id")
    if _mark_and_check_duplicate(update_id):
        logger.info("Update Telegram duplicato ignorato: update_id=%s", update_id)
        return {"status": "ignored", "reason": "duplicate"}

    message = update.get("message") or update.get("edited_message")
    if not isinstance(message, dict):
        return {"status": "ignored", "reason": "no_text"}

    text = str(message.get("text") or "").strip()
    if not text:
        return {"status": "ignored", "reason": "no_text"}

    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_id = chat.get("id")
    sender_id = sender.get("id")

    if not isinstance(chat_id, int) or not is_telegram_user_allowed(sender_id):
        logger.warning("Messaggio Telegram ignorato per mittente non autorizzato: sender_id=%s", sender_id)
        return {"status": "ignored", "reason": "unauthorized"}

    logger.info("Telegram update ricevuto: update_id=%s chat_id=%s", update_id, chat_id)

    command = _normalize_command(text) if text.startswith("/") else ""
    if command == "/start":
        welcome = (
            "Ciao! Sono MyCalBurn AI, connesso al tuo account Vertex AI.\n\n"
            "Puoi chiedermi:\n"
            "• Menu della dieta di oggi e sostituzioni pasti\n"
            "• Registra o consulta pesate e allenamenti\n"
            "• Registra acqua e tisane e verifica l'obiettivo giornaliero\n"
            "• Lista della spesa per i prossimi X giorni\n"
            "• Consigli di allenamento dal Coach\n\n"
            "Usa /nuova per avviare una nuova sessione di chat."
        )
        await send_telegram_message(chat_id, welcome)
        return {"status": "ok", "command": "start"}

    if command in {"/new", "/nuova"}:
        reset_chat_session(chat_id)
        await send_telegram_message(
            chat_id,
            "Nuova sessione avviata. La memoria a lungo termine resta attiva su Vertex AI Memory Bank.",
        )
        return {"status": "ok", "command": "new"}

    today_iso = datetime.now().strftime("%Y-%m-%d")
    active_session_id = _get_active_session_id(chat_id, today_iso)

    await send_telegram_chat_action(chat_id, "typing")
    try:
        result = await client.send_message(
            user_id=get_telegram_user_email(),
            session_id=active_session_id,
            message=text,
        )
    except Exception as exc:
        logger.exception("Errore elaborazione messaggio Telegram tramite Agent Engine")
        await send_telegram_message(
            chat_id,
            "Errore temporaneo nella comunicazione con MyCalBurn. Riprova tra qualche secondo.",
        )
        return {"status": "error", "detail": str(exc)}

    session_id = result.get("session_id")
    if session_id:
        prev = _chat_sessions.get(chat_id)
        turns = (
            int(prev.get("turns") or 0) + 1
            if isinstance(prev, dict) and prev.get("session_id") == str(session_id) and prev.get("date") == today_iso
            else 1
        )
        _chat_sessions[chat_id] = {
            "session_id": str(session_id),
            "date": today_iso,
            "turns": turns,
        }

    if any(t in DIET_WRITE_TOOLS for t in result.get("tools_used", [])):
        invalida_cache_dieta()

    reply = (result.get("reply") or "").strip() or "Non ho ricevuto una risposta dall'assistente."
    await send_telegram_message(chat_id, reply)
    logger.info(
        "Telegram risposta inviata: chat_id=%s author=%s tools=%s",
        chat_id,
        result.get("author"),
        result.get("tools_used", []),
    )
    return {
        "status": "ok",
        "session_id": session_id,
        "author": result.get("author"),
    }
