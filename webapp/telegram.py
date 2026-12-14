import asyncio
from collections import deque
from datetime import datetime, timedelta
import hmac
import logging
import os
import re
from typing import Any, Optional

import httpx

from mycalburn_agents.tools import (
    DIET_WRITE_TOOLS,
    _parse_diet_rows,
    invalida_cache_dieta,
    leggi_dieta,
    leggi_idratazione_giorno,
    leggi_pasti_giorno,
    leggi_storico_allenamenti,
    registra_liquidi,
    registra_pasto,
    registra_pesata,
    valida_data,
)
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


_AI_COMPLEX_RE = re.compile(
    r"\b(invece|cambiato|cambia|cambiamo|sostitui\w*|ribilancia\w*|adegua\w*|spesa|lista|consigli\w*|allenament\w*|estend\w*|settiman\w*|prossim\w*)\b",
    re.IGNORECASE,
)

_CONTAINER_ML = {
    "bicchiere": 250,
    "bicchieri": 250,
    "tazza": 250,
    "tazze": 250,
    "bottiglietta": 500,
    "bottigliette": 500,
    "bottiglia": 500,
    "bottiglie": 500,
    "borraccia": 750,
    "borracce": 750,
}

_PASTO_FIELD_MAP = {
    "colazione": "colazione",
    "spuntino": "spuntini",
    "spuntini": "spuntini",
    "pranzo": "pranzo",
    "cena": "cena",
}


def _extract_drink_type(lower_text: str) -> str:
    if "tisana" in lower_text:
        return "tisana"
    if "tè verde" in lower_text or "te verde" in lower_text or "tè" in lower_text:
        return "tè"
    if "infuso" in lower_text:
        return "infuso"
    if "elettrolit" in lower_text:
        return "elettroliti"
    return "acqua"


def _parse_hydration_fast(text: str) -> Optional[tuple[Optional[int], str]]:
    """Riconosce comandi o frasi brevi sui liquidi; restituisce (ml | None per riepilogo, tipo)."""
    cleaned = text.strip()
    lower = cleaned.lower()

    if lower in {"/liquidi", "/idratazione", "/acqua", "idratazione", "idratazione oggi", "liquidi oggi"}:
        return None, "acqua"
    if re.fullmatch(r"quant[oa]\s+(?:acqua|liquidi|ho\s+bevuto).*oggi\??", lower):
        return None, "acqua"

    if not cleaned.startswith("/") and not re.search(
        r"\b(acqua|tisana|liquidi|idratazione|t[eè]|infuso|elettrolit\w*|bicchier\w*|bottigli\w*|borracci\w*|tazz\w*|bevut[oa])\b",
        lower,
    ):
        return None, ""

    if cleaned.startswith("/") and not re.match(r"^/(?:acqua|tisana|liquidi|idratazione)\b", lower):
        return None, ""

    tipo = _extract_drink_type(lower)
    if re.match(r"^/tisana\b", lower):
        tipo = "tisana"

    # Match esplicito quantità numerica con unità (ml / cl / l / lt / litri) o numero dopo /acqua /tisana
    m_unit = re.search(
        r"(\d+(?:[.,]\d+)?)\s*(ml|cl|lt|litri|litro|l)\b",
        lower,
    )
    if m_unit:
        val = float(m_unit.group(1).replace(",", "."))
        unit = m_unit.group(2)
        if unit in {"l", "lt", "litro", "litri"}:
            ml = int(round(val * 1000))
        elif unit == "cl":
            ml = int(round(val * 10))
        else:
            ml = int(round(val))
        return ml, tipo

    # Contenitori naturali (es. "2 bicchieri", "1 tazza tisana", "borraccia")
    m_cont = re.search(
        r"(?:(\d+)\s+)?(bicchieri?|tazz[ae]|bottigliett[ae]|bottigli[ae]|borracc[ia]+)\b",
        lower,
    )
    if m_cont:
        count = int(m_cont.group(1)) if m_cont.group(1) else 1
        unit_word = m_cont.group(2)
        base_ml = next((v for k, v in _CONTAINER_ML.items() if unit_word.startswith(k[:5])), 250)
        return count * base_ml, tipo

    # Numero nudo con comando /acqua 500 o /tisana 250 o "acqua 500"
    m_bare = re.match(
        r"^(?:/(?:acqua|tisana|liquidi)|(?:acqua|tisana))\s+(\d+(?:[.,]\d+)?)\s*$",
        lower,
    )
    if m_bare:
        raw_num = m_bare.group(1)
        val = float(raw_num.replace(",", "."))
        if ("," in raw_num or "." in raw_num) or val <= 10:
            return int(round(val * 1000)), tipo
        return int(round(val)), tipo

    return None, ""


async def _handle_hydration_fast(quantita_ml: Optional[int], tipo: str) -> dict[str, Any]:
    today_iso = datetime.now().strftime("%Y-%m-%d")
    prefix = ""
    if quantita_ml is not None:
        save_res = await asyncio.to_thread(registra_liquidi, quantita_ml, tipo, today_iso, "Telegram fast-path")
        if save_res.get("status") != "success":
            return {"action": "hydration_error", "reply": f"⚠️ {save_res.get('message', 'Quantità non valida.')}"}
        prefix = f"💧 Registrati {quantita_ml} ml di {tipo}.\n"

    summary_res, workouts_res = await asyncio.gather(
        asyncio.to_thread(leggi_idratazione_giorno, today_iso),
        asyncio.to_thread(leggi_storico_allenamenti, 5, None),
    )
    tot_ml = int(summary_res.get("totale_ml") or 0) if summary_res.get("status") == "success" else 0
    per_tipo = summary_res.get("per_tipo") or {}
    allenamenti = workouts_res.get("allenamenti", []) if workouts_res.get("status") == "success" else []
    has_workout = any(str(w.get("data", "")) == today_iso for w in allenamenti)
    target_ml = 3000 if has_workout else 2500
    remaining_ml = max(0, target_ml - tot_ml)

    breakdown = ", ".join(f"{k}: {v} ml" for k, v in per_tipo.items())
    detail_line = f" ({breakdown})" if breakdown else ""
    if remaining_ml == 0:
        target_line = f"🎯 Obiettivo raggiunto! ({tot_ml} / {target_ml} ml)"
    else:
        target_line = f"📊 Totale oggi: {tot_ml} / {target_ml} ml{detail_line} — mancano {remaining_ml} ml."

    return {"action": "hydration", "reply": f"{prefix}{target_line}".strip()}


async def _handle_menu_fast(date_iso: str) -> dict[str, Any]:
    dieta_res, pasti_res = await asyncio.gather(
        asyncio.to_thread(leggi_dieta),
        asyncio.to_thread(leggi_pasti_giorno, date_iso),
    )
    if dieta_res.get("status") != "success":
        return {"action": "menu_error", "reply": f"⚠️ Impossibile leggere la dieta: {dieta_res.get('message', '')}"}

    dd_mm = datetime.strptime(date_iso, "%Y-%m-%d").strftime("%d/%m")
    rows = _parse_diet_rows(dieta_res.get("contenuto", ""))
    row = rows.get(dd_mm)
    if row is None:
        return {
            "action": "menu_missing",
            "reply": f"📅 Il giorno {date_iso} ({dd_mm}) non è coperto dal menu attuale. Scrivimi pure 'Estendi menu +7 giorni' se vuoi generarlo con l'AI.",
        }

    per_pasto = pasti_res.get("per_pasto", {}) if pasti_res.get("status") == "success" else {}
    completati = int(pasti_res.get("completati") or 0) if pasti_res.get("status") == "success" else 0

    def _meal_line(label: str, key: str) -> str:
        log = per_pasto.get(key)
        stato = str(log.get("stato", "")) if isinstance(log, dict) else ""
        mark = " ✓" if stato == "fatto" else (" ✎" if stato == "sostituito" else (" ⏭" if stato == "saltato" else ""))
        desc = row.get(key, "")
        if stato == "sostituito" and isinstance(log, dict) and log.get("consumato"):
            return f"• {label}{mark}: {log['consumato']} (piano: {desc})"
        return f"• {label}{mark}: {desc}"

    attivita = str(row.get("attivita", "")).replace("**", "").strip()
    reply = (
        f"🍽️ Menu {row.get('giorno', '')} {date_iso}\n"
        f"🎯 {row.get('kcal', '')} kcal · {row.get('proteine', '')} g prot · {attivita}\n"
        f"Avanzamento: {completati}/4 pasti\n\n"
        f"{_meal_line('Colazione', 'colazione')}\n"
        f"{_meal_line('Spuntini', 'spuntini')}\n"
        f"{_meal_line('Pranzo', 'pranzo')}\n"
        f"{_meal_line('Cena', 'cena')}"
    )
    return {"action": "menu", "reply": reply}


async def _try_fast_path(text: str) -> Optional[dict[str, Any]]:
    """Intercetta log e query deterministiche comuni su Telegram a 0 token LLM."""
    cleaned = text.strip()
    if not cleaned:
        return None

    lower = cleaned.lower()
    if not cleaned.startswith("/") and _AI_COMPLEX_RE.search(lower):
        return None

    # 1. Menu (/menu, /menu oggi, /menu domani, /menu YYYY-MM-DD, "menu oggi", "menu domani")
    m_menu = re.match(
        r"^(?:/menu|menu(?:\s+di)?)(?:\s+(oggi|domani|\d{4}-\d{2}-\d{2}))?$",
        lower,
    )
    if m_menu:
        arg = m_menu.group(1)
        today_dt = datetime.now()
        if arg == "domani":
            target_iso = (today_dt + timedelta(days=1)).strftime("%Y-%m-%d")
        elif arg and arg != "oggi":
            target_iso, err = valida_data(arg)
            if err or not target_iso:
                return {"action": "menu_error", "reply": f"⚠️ {err or 'Data non valida.'}"}
        else:
            target_iso = today_dt.strftime("%Y-%m-%d")
        return await _handle_menu_fast(target_iso)

    # 2. Pesate (/peso 94.8 note, /pesata 94.8, "peso 94.8 note")
    m_peso = re.match(
        r"^(?:/?(?:peso|pesata)\b(?:\s+oggi)?\s*:?\s*|oggi\s+peso\s+)(\d{2,3}(?:[.,]\d{1,2})?)\s*(?:kg)?(?:\s+(.*))?$",
        cleaned,
        re.IGNORECASE,
    )
    if m_peso:
        peso_val = float(m_peso.group(1).replace(",", "."))
        note_val = (m_peso.group(2) or "").strip()
        save_res = await asyncio.to_thread(registra_pesata, peso_val, None, note_val)
        if save_res.get("status") != "success":
            return {"action": "weight_error", "reply": f"⚠️ {save_res.get('message', 'Pesata non valida.')}"}
        note_txt = f" ({note_val})" if note_val else ""
        return {
            "action": "weight",
            "reply": f"⚖️ Pesata registrata: {save_res['peso_kg']} kg il {save_res['data']}{note_txt}.",
        }

    # 3. Pasti fatti / saltati (/fatto pranzo, "colazione fatta", "ho saltato spuntino")
    m_meal_cmd = re.match(
        r"^/(fatto|saltato)\s+(colazione|spuntini?|pranzo|cena)$",
        lower,
    )
    m_meal_nat1 = re.match(
        r"^(?:ho\s+)?(fatto|fatta|saltato|saltata)\s+(?:la\s+|lo\s+|il\s+)?(colazione|spuntini?|pranzo|cena)(?:\s+oggi)?$",
        lower,
    )
    m_meal_nat2 = re.match(
        r"^(colazione|spuntini?|pranzo|cena)\s+(fatto|fatta|saltato|saltata)(?:\s+oggi)?$",
        lower,
    )
    meal_stato: Optional[str] = None
    meal_raw: Optional[str] = None
    if m_meal_cmd:
        meal_stato = m_meal_cmd.group(1)
        meal_raw = m_meal_cmd.group(2)
    elif m_meal_nat1:
        meal_stato = "fatto" if m_meal_nat1.group(1).startswith("fatt") else "saltato"
        meal_raw = m_meal_nat1.group(2)
    elif m_meal_nat2:
        meal_raw = m_meal_nat2.group(1)
        meal_stato = "fatto" if m_meal_nat2.group(2).startswith("fatt") else "saltato"

    if meal_stato and meal_raw:
        pasto_key = _PASTO_FIELD_MAP[meal_raw]
        today_iso = datetime.now().strftime("%Y-%m-%d")
        dieta_res = await asyncio.to_thread(leggi_dieta)
        previsto = ""
        if dieta_res.get("status") == "success":
            dd_mm = datetime.strptime(today_iso, "%Y-%m-%d").strftime("%d/%m")
            row = _parse_diet_rows(dieta_res.get("contenuto", "")).get(dd_mm)
            if row:
                previsto = row.get(pasto_key, "")
        save_res = await asyncio.to_thread(registra_pasto, pasto_key, meal_stato, None, today_iso, "", previsto)
        if save_res.get("status") != "success":
            return {"action": "meal_error", "reply": f"⚠️ {save_res.get('message', 'Errore salvataggio pasto.')}"}
        day_res = await asyncio.to_thread(leggi_pasti_giorno, today_iso)
        completati = int(day_res.get("completati") or 0) if day_res.get("status") == "success" else 0
        icon = "✅" if meal_stato == "fatto" else "⏭️"
        return {
            "action": "meal_log",
            "reply": f"{icon} Pasto '{pasto_key}' segnato come {meal_stato} ({completati}/4 completati oggi).",
        }

    # 4. Liquidi / Idratazione
    quantita_ml, tipo = _parse_hydration_fast(cleaned)
    if quantita_ml is not None or tipo == "acqua":
        return await _handle_hydration_fast(quantita_ml, tipo or "acqua")

    return None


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
    if command in {"/start", "/aiuto", "/help"}:
        welcome = (
            "Ciao! Sono MyCalBurn AI, connesso al tuo account Vertex AI.\n\n"
            "⚡ Comandi rapidi a 0 costi AI:\n"
            "• /menu (o /menu domani) — Menu del giorno\n"
            "• /acqua 500 o /tisana 250 (o '1,5 lt acqua') — Registra liquidi\n"
            "• /peso 94.8 — Registra una pesata\n"
            "• /fatto colazione (o 'pranzo fatto') — Segna pasto\n\n"
            "🤖 Richieste intelligenti (con Coach & Nutrizionista AI):\n"
            "• Sostituzioni pasto con ribilanciamento automatico\n"
            "• Lista della spesa per i prossimi X giorni\n"
            "• Consigli di allenamento ed estensione menu\n\n"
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

    fast_res = await _try_fast_path(text)
    if fast_res is not None:
        await send_telegram_message(chat_id, fast_res["reply"])
        logger.info("Telegram fast-path (0 AI): chat_id=%s action=%s", chat_id, fast_res["action"])
        return {"status": "ok", "fast_path": True, "action": fast_res["action"]}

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
