import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from mycalburn_agents.tools import (
    DIET_WRITE_TOOLS,
    aggiorna_pasto_giorno,
    calcola_copertura_dieta,
    elimina_allenamento,
    invalida_cache_dieta,
    leggi_dieta,
    leggi_idratazione_giorno,
    leggi_pasti_giorno,
    leggi_storico_allenamenti,
    leggi_storico_pesate,
    registra_allenamento,
    registra_liquidi,
    registra_pasto,
    registra_pesata,
    rimuovi_pasto,
    valida_data,
)
from webapp.agent_client import AgentEngineClient
from webapp.auth import (
    SESSION_COOKIE_NAME,
    create_session_token,
    get_current_user,
    get_google_client_id,
    get_optional_user,
    is_dev_bypass_enabled,
    verify_google_id_token,
)
from webapp.strava import (
    build_authorize_url,
    create_oauth_state,
    delete_strava_tokens,
    exchange_code_for_tokens,
    is_strava_configured,
    load_strava_tokens,
    process_strava_webhook_event,
    sync_recent_activities,
    verify_oauth_state,
    verify_strava_webhook_token,
)
from webapp.telegram import (
    is_telegram_configured,
    process_telegram_update,
    verify_telegram_secret,
)

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
STATIC_DIR = Path(__file__).resolve().parent / "static"
WRITE_TOOLS = {
    "registra_pesata",
    "registra_allenamento",
    "aggiorna_dieta",
    "aggiorna_pasto_giorno",
    "aggiorna_target_giorno",
    "aggiungi_giorni_menu",
    "registra_liquidi",
    "registra_pasto",
}
logger = logging.getLogger(__name__)

app = FastAPI(title="MyCalBurn Web App", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

agent_client = AgentEngineClient()


class GoogleAuthRequest(BaseModel):
    credential: str


class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = None


class PesataRequest(BaseModel):
    peso_kg: float
    data: Optional[str] = None
    note: str = ""


class AllenamentoRequest(BaseModel):
    tipo: str
    durata_min: int
    calorie_stimate: Optional[int] = None
    data: Optional[str] = None
    note: str = ""
    forza_duplicato: bool = False


class IdratazioneRequest(BaseModel):
    quantita_ml: int
    tipo: str = "acqua"
    data: Optional[str] = None
    note: str = ""


class PastoRequest(BaseModel):
    pasto: str
    stato: str = "fatto"
    consumato: Optional[str] = None
    previsto: str = ""
    data: Optional[str] = None
    note: str = ""


class MenuPastoPatchRequest(BaseModel):
    data: str
    pasto: str
    nuovo_testo: str
    motivo_modifica: str = "Modifica manuale da Web App"


def parse_today_menu(markdown: str, target_date: Optional[str] = None) -> Optional[dict[str, str]]:
    """Estrae dalla tabella Markdown della dieta la riga corrispondente al giorno DD/MM."""
    if not markdown:
        return None
    day_key = target_date or datetime.now().strftime("%d/%m")
    pattern = re.compile(rf"^\|\s*\*\*{re.escape(day_key)}\*\*\s*\|")
    for line in markdown.splitlines():
        stripped = line.strip()
        if not pattern.match(stripped):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 9:
            continue
        return {
            "data": cells[0].replace("*", "").strip(),
            "giorno": cells[1].replace("*", "").strip(),
            "attivita": cells[2],
            "kcal": cells[3],
            "proteine": cells[4],
            "colazione": cells[5],
            "spuntini": cells[6],
            "pranzo": cells[7],
            "cena": cells[8],
        }
    return None


@app.get("/")
async def index() -> FileResponse:
    """Serve la Single Page Application."""
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
async def favicon() -> FileResponse:
    """Serve l'icona dell'app come favicon."""
    return FileResponse(STATIC_DIR / "img" / "icon-192.png", media_type="image/png")


@app.get("/health")
async def health() -> dict[str, Any]:
    """Health check endpoint per Cloud Run."""
    return {
        "status": "ok",
        "agent_engine_id": agent_client.agent_engine_id,
        "telegram_configured": is_telegram_configured(),
        "strava_configured": is_strava_configured(),
    }


@app.get("/api/auth/config")
async def auth_config(request: Request) -> dict[str, Any]:
    """Restituisce lo stato di autenticazione corrente e la config OAuth pubblica."""
    user = get_optional_user(request)
    return {
        "google_client_id": get_google_client_id(),
        "dev_bypass": is_dev_bypass_enabled(),
        "authenticated": user is not None,
        "user": user,
    }


@app.post("/api/auth/google")
async def auth_google(
    payload: GoogleAuthRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    """Verifica il token Google Identity Services e imposta il cookie HttpOnly di sessione."""
    user = verify_google_id_token(payload.credential)
    token = create_session_token(user)
    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https,
        max_age=86400 * 7,
        path="/",
    )
    return {"status": "ok", "user": user}


@app.post("/api/auth/logout")
async def auth_logout(response: Response) -> dict[str, str]:
    """Rimuove il cookie di sessione."""
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return {"status": "ok"}


async def _safe_load_strava_tokens() -> Optional[dict[str, Any]]:
    try:
        return await asyncio.to_thread(load_strava_tokens)
    except Exception:
        logger.warning("Impossibile leggere lo stato Strava da Firestore", exc_info=True)
        return None


@app.get("/api/dashboard")
async def get_dashboard(
    fresh: bool = False,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Restituisce KPI, storico pesate, allenamenti recenti, idratazione e menu del giorno."""
    if fresh:
        invalida_cache_dieta()
    pesate_res, allenamenti_res, dieta_res, idratazione_res, pasti_res, strava_tokens = await asyncio.gather(
        asyncio.to_thread(leggi_storico_pesate, 30),
        asyncio.to_thread(leggi_storico_allenamenti, 20, None),
        asyncio.to_thread(leggi_dieta),
        asyncio.to_thread(leggi_idratazione_giorno),
        asyncio.to_thread(leggi_pasti_giorno),
        _safe_load_strava_tokens(),
    )

    pesate = pesate_res.get("pesate", []) if pesate_res.get("status") == "success" else []
    allenamenti = (
        allenamenti_res.get("allenamenti", [])
        if allenamenti_res.get("status") == "success"
        else []
    )
    dieta_md = dieta_res.get("contenuto", "") if dieta_res.get("status") == "success" else ""
    menu_oggi = parse_today_menu(dieta_md)
    idratazione = (
        idratazione_res
        if idratazione_res.get("status") == "success"
        else {"totale_ml": 0, "totale_litri": 0.0, "per_tipo": {}, "count": 0, "registrazioni": []}
    )
    pasti = (
        pasti_res
        if isinstance(pasti_res, dict) and pasti_res.get("status") == "success"
        else {
            "completati": 0,
            "totale_pasti": 4,
            "fatti": 0,
            "sostituiti": 0,
            "saltati": 0,
            "per_pasto": {},
            "registrazioni": [],
        }
    )

    latest_weight = pesate[0]["peso_kg"] if pesate else None
    latest_weight_date = pesate[0]["data"] if pesate else None
    weight_delta = (
        round(pesate[0]["peso_kg"] - pesate[1]["peso_kg"], 2)
        if len(pesate) >= 2
        else None
    )

    today_dt = datetime.now()
    today_iso = today_dt.strftime("%Y-%m-%d")
    has_workout_today = any(str(item.get("data", "")) == today_iso for item in allenamenti)
    hydration_target_ml = 3000 if has_workout_today else 2500

    recent_minutes = 0
    recent_sessions = 0
    for item in allenamenti:
        try:
            item_dt = datetime.strptime(str(item.get("data", "")), "%Y-%m-%d")
        except ValueError:
            continue
        if 0 <= (today_dt - item_dt).days <= 6:
            recent_sessions += 1
            recent_minutes += int(item.get("durata_min") or 0)

    return {
        "user": user,
        "kpi": {
            "latest_weight": latest_weight,
            "latest_weight_date": latest_weight_date,
            "weight_delta": weight_delta,
            "week_sessions": recent_sessions,
            "week_minutes": recent_minutes,
            "hydration_ml": idratazione.get("totale_ml", 0),
            "hydration_litri": idratazione.get("totale_litri", 0.0),
            "hydration_target_ml": hydration_target_ml,
        },
        "pesate": pesate,
        "allenamenti": allenamenti,
        "idratazione": idratazione,
        "pasti": pasti,
        "menu_oggi": menu_oggi,
        "copertura_piano": calcola_copertura_dieta(dieta_md, oggi=today_iso),
        "dieta_markdown": dieta_md,
        "dieta_error": dieta_res.get("message") if dieta_res.get("status") != "success" else None,
        "strava": {
            "configured": is_strava_configured(),
            "connected": bool(strava_tokens),
            "athlete_name": (strava_tokens or {}).get("athlete_name", ""),
        },
    }


@app.post("/api/pesate")
async def post_pesata(
    payload: PesataRequest,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Registra una nuova pesata usando il tool validato."""
    res = await asyncio.to_thread(registra_pesata, payload.peso_kg, payload.data, payload.note)
    if res.get("status") != "success":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=res.get("message", "Errore registrazione pesata."),
        )
    return res


@app.post("/api/allenamenti")
async def post_allenamento(
    payload: AllenamentoRequest,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Registra un nuovo allenamento usando il tool validato (bloccando eventuali duplicati)."""
    res = await asyncio.to_thread(
        registra_allenamento,
        payload.tipo,
        payload.durata_min,
        payload.calorie_stimate,
        payload.data,
        payload.note,
        payload.forza_duplicato,
    )
    if res.get("status") != "success":
        err_status = (
            status.HTTP_409_CONFLICT if res.get("duplicate") else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(
            status_code=err_status,
            detail=res.get("message", "Errore registrazione allenamento."),
        )
    return res


@app.delete("/api/allenamenti/{allenamento_id}")
async def delete_allenamento(
    allenamento_id: str,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Elimina un allenamento salvato su Firestore dato il suo ID."""
    res = await asyncio.to_thread(elimina_allenamento, allenamento_id)
    if res.get("status") != "success":
        err_status = (
            status.HTTP_404_NOT_FOUND if res.get("not_found") else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(
            status_code=err_status,
            detail=res.get("message", "Errore eliminazione allenamento."),
        )
    return res


@app.post("/api/idratazione")
async def post_idratazione(
    payload: IdratazioneRequest,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Registra una nuova assunzione di liquidi usando il tool validato."""
    res = await asyncio.to_thread(
        registra_liquidi,
        payload.quantita_ml,
        payload.tipo,
        payload.data,
        payload.note,
    )
    if res.get("status") != "success":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=res.get("message", "Errore registrazione liquidi."),
        )
    return res


@app.get("/api/menu")
async def get_menu_day(
    data: Optional[str] = None,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Restituisce il menu previsto e lo stato dei pasti per una data specifica (ieri/oggi/domani)."""
    data_iso, err_data = valida_data(data)
    if err_data or data_iso is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=err_data or "Data non valida.",
        )

    dd_mm = datetime.strptime(data_iso, "%Y-%m-%d").strftime("%d/%m")
    today_iso = datetime.now().strftime("%Y-%m-%d")

    dieta_res, pasti_res = await asyncio.gather(
        asyncio.to_thread(leggi_dieta),
        asyncio.to_thread(leggi_pasti_giorno, data_iso),
    )
    dieta_md = dieta_res.get("contenuto", "") if dieta_res.get("status") == "success" else ""
    pasti = (
        pasti_res
        if isinstance(pasti_res, dict) and pasti_res.get("status") == "success"
        else {
            "completati": 0,
            "totale_pasti": 4,
            "fatti": 0,
            "sostituiti": 0,
            "saltati": 0,
            "per_pasto": {},
            "registrazioni": [],
        }
    )

    return {
        "data": data_iso,
        "is_today": data_iso == today_iso,
        "is_past": data_iso < today_iso,
        "is_future": data_iso > today_iso,
        "menu": parse_today_menu(dieta_md, target_date=dd_mm),
        "pasti": pasti,
        "dieta_error": dieta_res.get("message") if dieta_res.get("status") != "success" else None,
    }


@app.patch("/api/menu/pasto")
async def patch_menu_pasto(
    payload: MenuPastoPatchRequest,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Modifica direttamente un pasto del menu su dieta.md senza invocare l'LLM (0 token)."""
    res = await asyncio.to_thread(
        aggiorna_pasto_giorno,
        payload.data,
        payload.pasto,
        payload.nuovo_testo,
        payload.motivo_modifica,
    )
    if res.get("status") != "success":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=res.get("message", "Errore aggiornamento pasto nel menu."),
        )
    return res


@app.post("/api/pasti")
async def post_pasto(
    payload: PastoRequest,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Registra lo stato reale di un pasto della giornata su Firestore."""
    res = await asyncio.to_thread(
        registra_pasto,
        payload.pasto,
        payload.stato,
        payload.consumato,
        payload.data,
        payload.note,
        payload.previsto,
    )
    if res.get("status") != "success":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=res.get("message", "Errore registrazione pasto."),
        )
    return res


@app.delete("/api/pasti/{pasto}")
async def delete_pasto(
    pasto: str,
    data: Optional[str] = None,
    _user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Annulla la registrazione di un pasto per una data su Firestore."""
    res = await asyncio.to_thread(rimuovi_pasto, pasto, data)
    if res.get("status") != "success":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=res.get("message", "Errore rimozione pasto."),
        )
    return res
async def get_sessions(user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Elenca le sessioni dell'utente su Vertex AI Agent Engine."""
    try:
        sessions = await agent_client.list_sessions(user_id=user["email"])
        return {"sessions": sessions}
    except Exception as exc:
        logger.exception("Errore elenco sessioni Agent Engine")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Errore elenco sessioni Agent Engine ({type(exc).__name__}): {exc}",
        ) from exc


@app.post("/api/sessions")
async def create_new_session(user: dict = Depends(get_current_user)) -> dict[str, str]:
    """Crea una nuova sessione su Vertex AI Agent Engine."""
    try:
        sid = await agent_client.create_session(user_id=user["email"])
        return {"session_id": sid}
    except Exception as exc:
        logger.exception("Errore creazione sessione Agent Engine")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Errore creazione sessione Agent Engine ({type(exc).__name__}): {exc}",
        ) from exc


@app.post("/api/chat")
async def chat(
    payload: ChatRequest,
    user: dict = Depends(get_current_user),
) -> dict[str, Any]:
    """Invia un messaggio all'orchestratore multi-agente su Vertex AI Agent Engine."""
    message = payload.message.strip()
    if not message:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Il messaggio non può essere vuoto.",
        )
    try:
        result = await agent_client.send_message(
            user_id=user["email"],
            session_id=payload.session_id,
            message=message,
        )
    except Exception as exc:
        logger.exception("Errore chiamata Agent Engine")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Errore chiamata Agent Engine ({type(exc).__name__}): {exc}",
        ) from exc

    tools_used = result.get("tools_used", [])
    if any(t in DIET_WRITE_TOOLS for t in tools_used):
        invalida_cache_dieta()
    result["refresh_dashboard"] = any(t in WRITE_TOOLS for t in tools_used)
    return result


@app.post("/api/telegram/webhook")
async def telegram_webhook(request: Request) -> dict[str, bool]:
    """Riceve gli update del bot Telegram e li elabora mantenendo la CPU attiva su Cloud Run."""
    if not is_telegram_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Telegram bot non configurato.",
        )

    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token")
    if not verify_telegram_secret(secret):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Secret webhook Telegram non valido.",
        )

    try:
        update = await request.json()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload JSON Telegram non valido.",
        ) from exc

    if not isinstance(update, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload JSON Telegram non valido.",
        )

    await process_telegram_update(update, agent_client)
    return {"ok": True}


def _external_strava_callback_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "https"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}/api/strava/callback"


@app.get("/api/strava/connect")
async def strava_connect(
    request: Request,
    user: dict = Depends(get_current_user),
) -> RedirectResponse:
    """Avvia il flusso OAuth2 verso Strava per l'utente autenticato."""
    if not is_strava_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Integrazione Strava non configurata.",
        )
    redirect_uri = _external_strava_callback_url(request)
    oauth_state = create_oauth_state(user["email"])
    return RedirectResponse(url=build_authorize_url(redirect_uri=redirect_uri, state=oauth_state), status_code=307)


@app.get("/api/strava/callback")
async def strava_callback(
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> RedirectResponse:
    """Gestisce il callback OAuth2 di Strava salvando access/refresh token su Firestore."""
    if error:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Autorizzazione Strava annullata o rifiutata: {error}",
        )
    if not code or not state or not verify_oauth_state(state):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Parametro state o code OAuth Strava non valido.",
        )
    if not is_strava_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Integrazione Strava non configurata.",
        )
    try:
        await exchange_code_for_tokens(code)
    except Exception as exc:
        logger.exception("Errore scambio code OAuth Strava")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Errore connessione Strava ({type(exc).__name__}): {exc}",
        ) from exc
    return RedirectResponse(url="/?strava=connected#sec-allenamenti", status_code=302)


@app.post("/api/strava/sync")
async def strava_sync(_user: dict = Depends(get_current_user)) -> dict[str, Any]:
    """Sincronizza manualmente le ultime attività Strava su Firestore."""
    if not is_strava_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Integrazione Strava non configurata.",
        )
    try:
        return await sync_recent_activities(limit=5)
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Errore sincronizzazione manuale Strava")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Errore sincronizzazione Strava ({type(exc).__name__}): {exc}",
        ) from exc


@app.post("/api/strava/disconnect")
async def strava_disconnect(_user: dict = Depends(get_current_user)) -> dict[str, str]:
    """Disconnette l'account Strava rimuovendo i token salvati."""
    await asyncio.to_thread(delete_strava_tokens)
    return {"status": "ok"}


@app.get("/api/strava/webhook")
async def strava_webhook_verify(request: Request) -> dict[str, str]:
    """Risponde alla verifica challenge di sottoscrizione webhook Strava API v3."""
    if not is_strava_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Integrazione Strava non configurata.",
        )
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")
    if mode != "subscribe" or not challenge or not verify_strava_webhook_token(token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Verifica webhook Strava non valida.",
        )
    return {"hub.challenge": challenge}


@app.post("/api/strava/webhook")
async def strava_webhook_event(request: Request) -> dict[str, bool]:
    """Riceve gli eventi push da Strava e importa/aggiorna le attività in tempo reale."""
    if not is_strava_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Integrazione Strava non configurata.",
        )
    try:
        event = await request.json()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload JSON Strava non valido.",
        ) from exc
    if not isinstance(event, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Payload JSON Strava non valido.",
        )
    try:
        await process_strava_webhook_event(event)
    except Exception:
        logger.exception("Errore elaborazione evento webhook Strava")
    return {"ok": True}
