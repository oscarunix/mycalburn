import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from webapp import agent_client, auth, main, strava, telegram


def test_session_token_create_verify_tamper_and_expiry(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "unit-test-secret-key")
    user = {"email": "oscar@example.com", "name": "Oscar", "picture": "", "sub": "123"}

    token = auth.create_session_token(user, ttl_seconds=3600)
    parsed = auth.verify_session_token(token)
    assert parsed == user

    # Token manomesso
    payload_part, sig_part = token.split(".", 1)
    tampered = f"{payload_part}.{'A' if sig_part[0] != 'A' else 'B'}{sig_part[1:]}"
    assert auth.verify_session_token(tampered) is None

    # Token scaduto
    expired = auth.create_session_token(user, ttl_seconds=-10)
    assert auth.verify_session_token(expired) is None


def test_verify_google_id_token_validation(monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    with pytest.raises(HTTPException) as exc_missing:
        auth.verify_google_id_token("dummy")
    assert exc_missing.value.status_code == 503

    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("ALLOWED_EMAILS", "oscar@example.com")

    monkeypatch.setattr(
        auth.id_token,
        "verify_oauth2_token",
        lambda *_args, **_kwargs: {
            "email": "Oscar@Example.com",
            "email_verified": True,
            "name": "Oscar",
            "picture": "https://example.com/p.png",
            "sub": "sub-1",
        },
    )
    user = auth.verify_google_id_token("valid-jwt")
    assert user["email"] == "oscar@example.com"
    assert user["name"] == "Oscar"

    # Email non verificata
    monkeypatch.setattr(
        auth.id_token,
        "verify_oauth2_token",
        lambda *_args, **_kwargs: {"email": "oscar@example.com", "email_verified": False},
    )
    with pytest.raises(HTTPException) as exc_unverified:
        auth.verify_google_id_token("jwt")
    assert exc_unverified.value.status_code == 403

    # Email fuori allowlist
    monkeypatch.setattr(
        auth.id_token,
        "verify_oauth2_token",
        lambda *_args, **_kwargs: {"email": "other@example.com", "email_verified": True},
    )
    with pytest.raises(HTTPException) as exc_forbidden:
        auth.verify_google_id_token("jwt")
    assert exc_forbidden.value.status_code == 403


def test_parse_today_menu():
    sample_md = """
| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |
| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |
| **11/12** | Ven | **Riposo + Pasto Libero** | 2.300 | 155 | Yogurt greco | Pera | Insalata tonno | Pizza casalinga |
"""
    parsed = main.parse_today_menu(sample_md, target_date="11/12")
    assert parsed is not None
    assert parsed["data"] == "11/12"
    assert parsed["giorno"] == "Ven"
    assert parsed["kcal"] == "2.300"
    assert parsed["colazione"] == "Yogurt greco"
    assert parsed["cena"] == "Pizza casalinga"
    assert main.parse_today_menu(sample_md, target_date="31/12") is None


def test_webapp_endpoints_auth_and_flows(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("ALLOWED_EMAILS", "oscar@example.com")
    monkeypatch.setenv("SESSION_SECRET", "unit-test-secret-key")
    monkeypatch.setenv("AUTH_DEV_BYPASS", "false")

    monkeypatch.setattr(
        auth.id_token,
        "verify_oauth2_token",
        lambda *_args, **_kwargs: {
            "email": "oscar@example.com",
            "email_verified": True,
            "name": "Oscar",
            "sub": "sub-oscar",
        },
    )

    monkeypatch.setattr(
        main,
        "leggi_storico_pesate",
        lambda limite=30: {
            "status": "success",
            "count": 2,
            "pesate": [
                {"id": "2", "data": "2026-12-11", "peso_kg": 95.4, "note": ""},
                {"id": "1", "data": "2026-12-10", "peso_kg": 95.8, "note": ""},
            ],
        },
    )
    monkeypatch.setattr(
        main,
        "leggi_storico_allenamenti",
        lambda limite=20, tipo=None: {
            "status": "success",
            "count": 1,
            "allenamenti": [
                {
                    "id": "a1",
                    "data": "2026-12-11",
                    "tipo": "bici indoor",
                    "durata_min": 45,
                    "calorie_stimate": 420,
                    "note": "",
                }
            ],
        },
    )
    monkeypatch.setattr(
        main,
        "leggi_dieta",
        lambda: {
            "status": "success",
            "file": "dieta.md",
            "contenuto": "# Piano\n| **11/12** | Ven | Riposo | 2.300 | 155 | Yogurt | Pera | Tonno | Pizza |",
        },
    )
    monkeypatch.setattr(
        main,
        "registra_pesata",
        lambda peso_kg, data=None, note="": (
            {"status": "error", "message": "Valore peso fuori intervallo plausibile."}
            if peso_kg >= 300
            else {
                "status": "success",
                "id": "p-new",
                "data": data or "2026-12-11",
                "peso_kg": peso_kg,
                "note": note,
            }
        ),
    )
    monkeypatch.setattr(
        main,
        "registra_allenamento",
        lambda tipo, durata_min, calorie_stimate=None, data=None, note="", forza_duplicato=False: (
            {
                "status": "error",
                "duplicate": True,
                "existing_id": "a-existing",
                "message": "Allenamento duplicato bloccato.",
            }
            if tipo == "pesi_dup" and not forza_duplicato
            else {
                "status": "success",
                "id": "a-new",
                "allenamento": {
                    "data": data or "2026-12-11",
                    "tipo": tipo,
                    "durata_min": durata_min,
                    "calorie_stimate": calorie_stimate,
                    "note": note,
                },
            }
        ),
    )
    monkeypatch.setattr(
        main,
        "elimina_allenamento",
        lambda allenamento_id: (
            {"status": "error", "not_found": True, "message": "Allenamento non trovato."}
            if allenamento_id == "missing"
            else {"status": "success", "id": allenamento_id, "deleted": True}
        ),
    )
    monkeypatch.setattr(
        main,
        "aggiorna_pasto_giorno",
        lambda data, pasto, nuovo_testo, motivo_modifica="": (
            {"status": "error", "message": "Pasto o data non validi."}
            if pasto not in {"colazione", "spuntini", "pranzo", "cena"} or "|" in nuovo_testo
            else {"status": "success", "data": data, "pasto": pasto, "nuovo_testo": nuovo_testo}
        ),
    )
    today_str = datetime.now().strftime("%Y-%m-%d")
    monkeypatch.setattr(
        main,
        "leggi_idratazione_giorno",
        lambda data=None: {
            "status": "success",
            "data": data or today_str,
            "totale_ml": 750,
            "totale_litri": 0.75,
            "per_tipo": {"acqua": 500, "tisana": 250},
            "count": 2,
            "registrazioni": [],
        },
    )
    monkeypatch.setattr(
        main,
        "registra_liquidi",
        lambda quantita_ml, tipo="acqua", data=None, note="": (
            {"status": "error", "message": "Quantità liquidi non valida."}
            if quantita_ml < 10 or quantita_ml > 5000
            else {
                "status": "success",
                "id": "h-new",
                "registrazione": {
                    "data": data or today_str,
                    "tipo": tipo,
                    "quantita_ml": quantita_ml,
                    "note": note,
                },
            }
        ),
    )
    monkeypatch.setattr(
        main,
        "leggi_pasti_giorno",
        lambda data=None: {
            "status": "success",
            "data": data or today_str,
            "completati": 1,
            "totale_pasti": 4,
            "fatti": 1,
            "sostituiti": 0,
            "saltati": 0,
            "per_pasto": {"colazione": {"pasto": "colazione", "stato": "fatto", "consumato": "Yogurt"}},
            "registrazioni": [],
        },
    )
    monkeypatch.setattr(
        main,
        "registra_pasto",
        lambda pasto, stato="fatto", consumato=None, data=None, note="", previsto="": (
            {"status": "error", "message": "Pasto non valido."}
            if pasto not in {"colazione", "spuntini", "pranzo", "cena"}
            else {
                "status": "success",
                "id": f"{data or today_str}_{pasto}",
                "registrazione": {"data": data or today_str, "pasto": pasto, "stato": stato, "consumato": consumato or previsto},
            }
        ),
    )
    monkeypatch.setattr(
        main,
        "rimuovi_pasto",
        lambda pasto, data=None: {"status": "success", "id": f"{data or today_str}_{pasto}", "deleted": True},
    )
    monkeypatch.setattr(
        main.agent_client,
        "send_message",
        AsyncMock(
            return_value={
                "session_id": "remote-sess-1",
                "reply": "Pesata registrata!",
                "author": "tracker_agent",
                "tools_used": ["transfer_to_agent", "registra_pesata"],
            }
        ),
    )

    client = TestClient(main.app)

    # Endpoint pubblici
    assert client.get("/").status_code == 200
    assert client.get("/health").json()["status"] == "ok"
    cfg = client.get("/api/auth/config").json()
    assert cfg["authenticated"] is False
    assert cfg["google_client_id"] == "test-client.apps.googleusercontent.com"

    # Endpoint protetti rifiutano accessi anonimi
    assert client.get("/api/dashboard").status_code == 401
    assert client.post("/api/chat", json={"message": "ciao"}).status_code == 401
    assert client.post("/api/pesate", json={"peso_kg": 95.0}).status_code == 401
    assert client.post("/api/idratazione", json={"quantita_ml": 250}).status_code == 401

    # Login con Google ID token
    login_res = client.post("/api/auth/google", json={"credential": "mock-google-jwt"})
    assert login_res.status_code == 200
    assert login_res.json()["user"]["email"] == "oscar@example.com"

    # Dashboard autenticata
    dash = client.get("/api/dashboard")
    assert dash.status_code == 200
    dash_json = dash.json()
    assert dash_json["kpi"]["latest_weight"] == 95.4
    assert dash_json["kpi"]["weight_delta"] == -0.4
    assert dash_json["kpi"]["hydration_ml"] == 750
    assert dash_json["kpi"]["hydration_target_ml"] in (2500, 3000)
    assert dash_json["pasti"]["completati"] == 1
    assert "copertura_piano" in dash_json
    assert dash_json["copertura_piano"]["totale_giorni"] == 1
    assert "aggiungi_giorni_menu" in main.WRITE_TOOLS

    # Quick-log pasti (POST + DELETE + validazione) & GET /api/menu multi-giorno
    assert client.post("/api/pasti", json={"pasto": "pranzo", "stato": "fatto"}).status_code == 200
    assert client.post("/api/pasti", json={"pasto": "invalido", "stato": "fatto"}).status_code == 400
    assert client.delete("/api/pasti/colazione").status_code == 200

    menu_prev = client.get("/api/menu?data=2026-12-11")
    assert menu_prev.status_code == 200
    menu_prev_json = menu_prev.json()
    assert menu_prev_json["data"] == "2026-12-11"
    assert menu_prev_json["menu"]["pranzo"] == "Tonno"
    assert menu_prev_json["pasti"]["completati"] == 1
    assert client.get("/api/menu?data=11/12/2026").status_code == 400

    # Quick-log pesata valida e non valida
    assert client.post("/api/pesate", json={"peso_kg": 95.2, "note": "mattina"}).status_code == 200
    assert client.post("/api/pesate", json={"peso_kg": 500.0}).status_code == 400

    # Quick-log idratazione valida e non valida
    assert client.post("/api/idratazione", json={"quantita_ml": 250, "tipo": "tisana"}).status_code == 200
    assert client.post("/api/idratazione", json={"quantita_ml": 9000}).status_code == 400

    # Quick-log allenamento + blocco duplicato 409 + DELETE allenamento
    all_res = client.post(
        "/api/allenamenti",
        json={"tipo": "pesi", "durata_min": 40, "calorie_stimate": 250},
    )
    assert all_res.status_code == 200
    assert (
        client.post(
            "/api/allenamenti",
            json={"tipo": "pesi_dup", "durata_min": 40, "calorie_stimate": 250},
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/allenamenti",
            json={"tipo": "pesi_dup", "durata_min": 40, "forza_duplicato": True},
        ).status_code
        == 200
    )
    assert client.delete("/api/allenamenti/a-new").status_code == 200
    assert client.delete("/api/allenamenti/missing").status_code == 404

    # Modifica diretta pasto a 0 AI (PATCH /api/menu/pasto)
    assert (
        client.patch(
            "/api/menu/pasto",
            json={"data": "2026-12-13", "pasto": "pranzo", "nuovo_testo": "Riso basmati e tonno"},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            "/api/menu/pasto",
            json={"data": "2026-12-13", "pasto": "invalido", "nuovo_testo": "Test"},
        ).status_code
        == 400
    )

    # Chat verso Agent Engine mockato
    chat_res = client.post("/api/chat", json={"message": "Registra pesata 95.2 kg"})
    assert chat_res.status_code == 200
    assert chat_res.json()["session_id"] == "remote-sess-1"
    assert chat_res.json()["refresh_dashboard"] is True

    # Logout revoca accesso
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/dashboard").status_code == 401


def test_agent_engine_client_retains_sdk_client(monkeypatch):
    fake_remote = MagicMock()
    fake_sdk_client = MagicMock()
    fake_sdk_client.runtimes.get.return_value = fake_remote
    mock_client_cls = MagicMock(return_value=fake_sdk_client)
    monkeypatch.setattr(agent_client.agentplatform, "Client", mock_client_cls)

    client = agent_client.AgentEngineClient(
        project="mycalburn",
        location="europe-west8",
        agent_engine_id="1234567890123456789",
    )
    remote = client._get_remote_agent()

    assert remote is fake_remote
    assert client._client is fake_sdk_client
    mock_client_cls.assert_called_once_with(project="mycalburn", location="europe-west8")
    fake_sdk_client.runtimes.get.assert_called_once_with(name=client.resource_name)


def test_agent_engine_client_raises_on_stream_error_event():
    async def _fake_stream(**_kwargs):
        yield {
            "author": "mycalburn_orchestrator",
            "error_code": "RESOURCE_EXHAUSTED",
            "error_message": "429 RESOURCE_EXHAUSTED",
            "content": None,
        }

    fake_remote = MagicMock()
    fake_remote.async_stream_query = _fake_stream

    client = agent_client.AgentEngineClient(
        project="mycalburn",
        location="europe-west8",
        agent_engine_id="1234567890123456789",
    )
    client._remote_agent = fake_remote

    with pytest.raises(RuntimeError, match="429 RESOURCE_EXHAUSTED"):
        asyncio.run(
            client.send_message(
                user_id="oscar@example.com",
                session_id="sess-1",
                message="Lista spesa 3 giorni",
            )
        )


def test_index_html_has_theme_toggle_and_cache_busting():
    client = TestClient(main.app)
    res = client.get("/")
    assert res.status_code == 200
    assert res.headers.get("cache-control") == "no-cache"
    html = res.text
    assert 'id="theme-toggle-btn"' in html
    assert "hero-banner" in html
    assert "login-hero.png" in html
    assert "/static/styles.css?v=20261212-5" in html
    assert "/static/app.js?v=20261212-5" in html
    assert 'id="strava-controls"' in html
    assert 'id="plan-expiry-banner"' in html
    assert 'id="menu-progress-badge"' in html
    assert 'id="menu-prev-day-btn"' in html
    assert 'id="menu-next-day-btn"' in html
    assert 'data-log-tab="liquidi"' in html

    js_res = client.get("/static/app.js?v=20261212-5")
    assert js_res.status_code == 200
    assert "Invia a Keep" in js_res.text
    assert "extractKeepChecklistText" in js_res.text
    assert "renderPlanExpiryBanner" in js_res.text
    assert "btn-delete-workout" in js_res.text
    assert "già registrato su Firestore" in js_res.text
    assert "Salva diretto (0 AI)" in js_res.text
    assert "/api/menu/pasto" in js_res.text
    assert "MAX_CHAT_SESSION_TURNS" in js_res.text
    assert "/api/pasti" in js_res.text
    assert "/api/menu" in js_res.text

    assert client.get("/favicon.ico").status_code == 200
    for asset in (
        "/static/img/icon-192.png",
        "/static/img/icon-512.png",
        "/static/img/login-hero.png",
        "/static/img/dashboard-hero.png",
        "/static/img/meal-colazione.png",
        "/static/img/meal-spuntini.png",
        "/static/img/meal-pranzo.png",
        "/static/img/meal-cena.png",
    ):
        assert client.get(asset).status_code == 200, f"Missing static asset: {asset}"


def test_telegram_split_message():
    assert telegram.split_telegram_message("") == []
    assert telegram.split_telegram_message("breve") == ["breve"]

    long_multiline = "\n".join(f"Riga numero {i} con testo" for i in range(40))
    chunks = telegram.split_telegram_message(long_multiline, max_len=120)
    assert len(chunks) > 1
    assert all(len(c) <= 120 for c in chunks)

    hard_word = "x" * 250
    hard_chunks = telegram.split_telegram_message(hard_word, max_len=100)
    assert [len(c) for c in hard_chunks] == [100, 100, 50]


def test_telegram_webhook_security_and_flows(monkeypatch):
    telegram.clear_all_sessions()
    client = TestClient(main.app)

    # 503 se TELEGRAM_BOT_TOKEN manca
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert client.post("/api/telegram/webhook", json={"message": {"text": "ciao"}}).status_code == 503
    assert client.get("/health").json()["telegram_configured"] is False

    # Configura Telegram
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:fake-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "super-secret")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "111222")
    monkeypatch.setenv("TELEGRAM_DEFAULT_USER_EMAIL", "user@example.com")
    assert client.get("/health").json()["telegram_configured"] is True

    # 403 se secret assente o errato
    assert client.post("/api/telegram/webhook", json={}).status_code == 403
    assert (
        client.post(
            "/api/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
            json={},
        ).status_code
        == 403
    )

    sent_messages: list[tuple[int, str]] = []
    sent_actions: list[tuple[int, str]] = []

    async def fake_send_message(chat_id: int, text: str) -> None:
        sent_messages.append((chat_id, text))

    async def fake_send_action(chat_id: int, action: str = "typing") -> None:
        sent_actions.append((chat_id, action))

    monkeypatch.setattr(telegram, "send_telegram_message", fake_send_message)
    monkeypatch.setattr(telegram, "send_telegram_chat_action", fake_send_action)

    mock_agent = AsyncMock(
        side_effect=[
            {
                "session_id": "tg-sess-1",
                "reply": "Registrati 500 ml di acqua!",
                "author": "hydration_agent",
                "tools_used": ["registra_liquidi"],
            },
            {
                "session_id": "tg-sess-1",
                "reply": "Sei a 500 ml oggi.",
                "author": "hydration_agent",
                "tools_used": ["leggi_idratazione_giorno"],
            },
        ]
    )
    monkeypatch.setattr(main.agent_client, "send_message", mock_agent)

    headers = {"X-Telegram-Bot-Api-Secret-Token": "super-secret"}

    # Utente non autorizzato ignorato senza chiamare Agent Engine
    res_unauth = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={"message": {"chat": {"id": 999999}, "from": {"id": 999999}, "text": "Ciao"}},
    )
    assert res_unauth.status_code == 200
    assert mock_agent.await_count == 0
    assert sent_messages == []

    # Comando /start
    res_start = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={"message": {"chat": {"id": 5001}, "from": {"id": 111222}, "text": "/start"}},
    )
    assert res_start.status_code == 200
    assert mock_agent.await_count == 0
    assert len(sent_messages) == 1
    assert "MyCalBurn AI" in sent_messages[0][1]

    # Primo messaggio utente autorizzato verso AI (es. consiglio coach) -> session_id=None
    res_msg1 = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={"message": {"chat": {"id": 5001}, "from": {"id": 111222}, "text": "Consigliami un allenamento per domani"}},
    )
    assert res_msg1.status_code == 200
    assert mock_agent.await_count == 1
    assert mock_agent.await_args_list[0].kwargs == {
        "user_id": "user@example.com",
        "session_id": None,
        "message": "Consigliami un allenamento per domani",
    }
    assert sent_actions == [(5001, "typing")]
    assert sent_messages[-1] == (5001, "Registrati 500 ml di acqua!")

    # Secondo messaggio stessa chat -> riusa session_id="tg-sess-1" (update_id=777)
    res_msg2 = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={"update_id": 777, "message": {"chat": {"id": 5001}, "from": {"id": 111222}, "text": "A quanto sono?"}},
    )
    assert res_msg2.status_code == 200
    assert mock_agent.await_count == 2
    assert mock_agent.await_args_list[1].kwargs["session_id"] == "tg-sess-1"
    assert sent_messages[-1] == (5001, "Sei a 500 ml oggi.")

    # Duplicate update_id=777 -> ignorato senza seconda chiamata Agent Engine
    res_dup = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={"update_id": 777, "message": {"chat": {"id": 5001}, "from": {"id": 111222}, "text": "A quanto sono?"}},
    )
    assert res_dup.status_code == 200
    assert mock_agent.await_count == 2

    # /nuova azzera la sessione salvata senza chiamare Agent Engine
    res_new = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={"message": {"chat": {"id": 5001}, "from": {"id": 111222}, "text": "/nuova"}},
    )
    assert res_new.status_code == 200
    assert mock_agent.await_count == 2
    assert 5001 not in telegram._chat_sessions
    assert "Nuova sessione avviata" in sent_messages[-1][1]
    telegram.clear_all_sessions()


def test_strava_activity_mapping():
    ride = strava.map_strava_activity_to_workout(
        {
            "id": 98765,
            "name": "Rulli Zwift Z2",
            "sport_type": "VirtualRide",
            "start_date_local": "2026-12-11T18:10:00Z",
            "moving_time": 2700,
            "kilojoules": 430.2,
            "distance": 24500.0,
            "total_elevation_gain": 180.0,
            "average_watts": 175.4,
            "average_heartrate": 141.2,
        }
    )
    assert ride == {
        "data": "2026-12-11",
        "tipo": "bici indoor",
        "durata_min": 45,
        "calorie_stimate": 430,
        "note": "Rulli Zwift Z2 · 24.5 km · +180 m · 175 W · 141 bpm · [Strava]",
        "source": "strava",
        "strava_activity_id": 98765,
    }

    hike = strava.map_strava_activity_to_workout(
        {
            "id": 11223,
            "name": "Anello Monte Generoso",
            "sport_type": "Hike",
            "start_date_local": "2026-12-10T09:00:00Z",
            "moving_time": 5400,
            "calories": 680.0,
            "distance": 8200.0,
            "total_elevation_gain": 520.0,
        }
    )
    assert hike["tipo"] == "escursione montagna"
    assert hike["durata_min"] == 90
    assert hike["calorie_stimate"] == 680

    run = strava.map_strava_activity_to_workout(
        {
            "id": 44556,
            "name": "Corsa serale",
            "sport_type": "Run",
            "start_date": "2026-12-09T19:00:00Z",
            "moving_time": 1800,
        }
    )
    assert run["tipo"] == "corsa"
    assert run["durata_min"] == 30
    assert run["calorie_stimate"] is None


def test_strava_webhook_verification_and_events(monkeypatch):
    client = TestClient(main.app)

    # 503 se credenziali Strava assenti
    monkeypatch.delenv("STRAVA_CLIENT_ID", raising=False)
    monkeypatch.delenv("STRAVA_CLIENT_SECRET", raising=False)
    assert client.get("/api/strava/webhook").status_code == 503
    assert client.post("/api/strava/webhook", json={}).status_code == 503
    assert client.get("/health").json()["strava_configured"] is False

    # Configura Strava
    monkeypatch.setenv("STRAVA_CLIENT_ID", "12345")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "strava-secret")
    monkeypatch.setenv("STRAVA_VERIFY_TOKEN", "verify-strava-tok")
    assert client.get("/health").json()["strava_configured"] is True

    # Challenge verification OK & 403 se token errato
    ok_res = client.get(
        "/api/strava/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "verify-strava-tok",
            "hub.challenge": "abc123",
        },
    )
    assert ok_res.status_code == 200
    assert ok_res.json() == {"hub.challenge": "abc123"}

    bad_res = client.get(
        "/api/strava/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong",
            "hub.challenge": "abc123",
        },
    )
    assert bad_res.status_code == 403

    # Fake Firestore in-memory per integrations/strava e allenamenti/strava_98765
    docs_store: dict[str, dict] = {
        "integrations/strava": {
            "athlete_id": 777111,
            "athlete_name": "Oscar Carrara",
            "access_token": "valid-access-tok",
            "refresh_token": "refresh-tok",
            "expires_at": 9999999999,
        }
    }

    class FakeSnap:
        def __init__(self, key: str):
            self._key = key

        @property
        def exists(self) -> bool:
            return self._key in docs_store

        def to_dict(self):
            return dict(docs_store[self._key])

    class FakeDocRef:
        def __init__(self, key: str):
            self._key = key

        def get(self):
            return FakeSnap(self._key)

        def set(self, data, merge=False):
            if merge and self._key in docs_store:
                docs_store[self._key].update(data)
            else:
                docs_store[self._key] = dict(data)

        def delete(self):
            docs_store.pop(self._key, None)

    class FakeCollection:
        def __init__(self, name: str):
            self._name = name

        def document(self, doc_id: str):
            return FakeDocRef(f"{self._name}/{doc_id}")

    class FakeDB:
        def collection(self, name: str):
            return FakeCollection(name)

    monkeypatch.setattr(strava, "_get_db", lambda: FakeDB())

    fetch_mock = AsyncMock(
        return_value={
            "id": 98765,
            "name": "Suunto Bici Mattina",
            "sport_type": "Ride",
            "start_date_local": "2026-12-11T08:00:00Z",
            "moving_time": 3600,
            "calories": 550,
            "distance": 30000,
            "total_elevation_gain": 310,
            "average_heartrate": 138,
        }
    )
    monkeypatch.setattr(strava, "fetch_strava_activity", fetch_mock)
    tg_notify_mock = AsyncMock()
    monkeypatch.setattr(strava, "notify_telegram_strava_workout", tg_notify_mock)

    # Evento create con owner autorizzato
    res_create = client.post(
        "/api/strava/webhook",
        json={
            "object_type": "activity",
            "aspect_type": "create",
            "object_id": 98765,
            "owner_id": 777111,
        },
    )
    assert res_create.status_code == 200
    assert res_create.json() == {"ok": True}
    assert "allenamenti/strava_98765" in docs_store
    saved_workout = docs_store["allenamenti/strava_98765"]
    assert saved_workout["tipo"] == "bici"
    assert saved_workout["durata_min"] == 60
    assert saved_workout["calorie_stimate"] == 550
    tg_notify_mock.assert_awaited_once()

    # Evento da altro athlete_id -> ignorato
    res_other = client.post(
        "/api/strava/webhook",
        json={
            "object_type": "activity",
            "aspect_type": "create",
            "object_id": 55555,
            "owner_id": 999999,
        },
    )
    assert res_other.status_code == 200
    assert "allenamenti/strava_55555" not in docs_store

    # Evento delete -> rimuove strava_98765
    res_delete = client.post(
        "/api/strava/webhook",
        json={
            "object_type": "activity",
            "aspect_type": "delete",
            "object_id": 98765,
            "owner_id": 777111,
        },
    )
    assert res_delete.status_code == 200
    assert "allenamenti/strava_98765" not in docs_store


def test_strava_oauth_state_and_sync_endpoints(monkeypatch):
    monkeypatch.setenv("SESSION_SECRET", "unit-test-secret-key")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "test-client.apps.googleusercontent.com")
    monkeypatch.setenv("ALLOWED_EMAILS", "oscar@example.com")
    monkeypatch.setenv("AUTH_DEV_BYPASS", "false")
    monkeypatch.setenv("STRAVA_CLIENT_ID", "12345")
    monkeypatch.setenv("STRAVA_CLIENT_SECRET", "strava-secret")

    oauth_state = strava.create_oauth_state("oscar@example.com", ttl_seconds=600)
    assert strava.verify_oauth_state(oauth_state) == "oscar@example.com"
    assert strava.verify_oauth_state(f"{oauth_state}tampered") is None

    monkeypatch.setattr(
        auth.id_token,
        "verify_oauth2_token",
        lambda *_args, **_kwargs: {
            "email": "oscar@example.com",
            "email_verified": True,
            "name": "Oscar",
            "sub": "sub-oscar",
        },
    )
    monkeypatch.setattr(
        main,
        "sync_recent_activities",
        AsyncMock(return_value={"status": "success", "imported": 2, "skipped": 3, "total_checked": 5}),
    )

    client = TestClient(main.app)
    assert client.get("/api/strava/connect", follow_redirects=False).status_code == 401
    assert client.post("/api/strava/sync").status_code == 401

    assert client.post("/api/auth/google", json={"credential": "mock-jwt"}).status_code == 200

    conn_res = client.get("/api/strava/connect", follow_redirects=False)
    assert conn_res.status_code == 307
    assert "https://www.strava.com/oauth/authorize?" in conn_res.headers["location"]
    assert "scope=activity%3Aread_all" in conn_res.headers["location"]

    sync_res = client.post("/api/strava/sync")
    assert sync_res.status_code == 200
    assert sync_res.json() == {"status": "success", "imported": 2, "skipped": 3, "total_checked": 5}


def test_upsert_strava_workout_removes_matching_manual_duplicate(monkeypatch):
    docs_store = {
        "manual_dup": {
            "data": "2026-12-12",
            "tipo": "pesi",
            "durata_min": 34,
            "calorie_stimate": 292,
            "note": "",
        },
        "manual_other": {
            "data": "2026-12-12",
            "tipo": "bici indoor",
            "durata_min": 45,
            "calorie_stimate": 400,
            "note": "Sessione serale",
        },
    }

    class FakeSnap:
        def __init__(self, doc_id: str):
            self.id = doc_id

        @property
        def exists(self) -> bool:
            return self.id in docs_store

        def to_dict(self):
            return dict(docs_store[self.id])

    class FakeDocRef:
        def __init__(self, doc_id: str):
            self.id = doc_id

        def get(self):
            return FakeSnap(self.id)

        def set(self, data, merge=False):
            if merge and self.id in docs_store:
                docs_store[self.id].update(data)
            else:
                docs_store[self.id] = dict(data)

        def delete(self):
            docs_store.pop(self.id, None)

    class FakeQuery:
        def __init__(self, target_date: str):
            self._target_date = target_date

        def stream(self):
            return [FakeSnap(k) for k, v in list(docs_store.items()) if v.get("data") == self._target_date]

    class FakeCollection:
        def document(self, doc_id: str):
            return FakeDocRef(doc_id)

        def where(self, _field: str, _op: str, value: str):
            return FakeQuery(value)

    class FakeDB:
        def collection(self, _name: str):
            return FakeCollection()

    monkeypatch.setattr(strava, "_get_db", lambda: FakeDB())

    doc_id, is_new = strava.upsert_strava_workout(
        {
            "data": "2026-12-12",
            "tipo": "pesi",
            "durata_min": 34,
            "calorie_stimate": 292,
            "note": "Allenamento con i pesi · [Strava]",
            "source": "strava",
            "strava_activity_id": 21316226075,
        }
    )
    assert doc_id == "strava_21316226075"
    assert is_new is True
    assert "strava_21316226075" in docs_store
    assert "manual_dup" not in docs_store
    assert "manual_other" in docs_store


def test_telegram_session_auto_rotation(monkeypatch):
    telegram.clear_all_sessions()
    monkeypatch.setattr(telegram, "MAX_SESSION_TURNS", 2)

    telegram._chat_sessions[7001] = {"session_id": "sess-old", "date": "2026-12-11", "turns": 1}
    assert telegram._get_active_session_id(7001, "2026-12-12") is None
    assert 7001 not in telegram._chat_sessions

    telegram._chat_sessions[7002] = {"session_id": "sess-day", "date": "2026-12-12", "turns": 1}
    assert telegram._get_active_session_id(7002, "2026-12-12") == "sess-day"

    telegram._chat_sessions[7002]["turns"] = 2
    assert telegram._get_active_session_id(7002, "2026-12-12") is None
    assert 7002 not in telegram._chat_sessions
    telegram.clear_all_sessions()


def test_telegram_zero_token_fast_path(monkeypatch):
    telegram.clear_all_sessions()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:fake-token")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "super-secret")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_IDS", "111222")

    sent_messages: list[tuple[int, str]] = []
    liquid_calls: list[tuple[int, str]] = []
    weight_calls: list[tuple[float, str]] = []
    meal_calls: list[tuple[str, str, str]] = []

    async def fake_send_message(chat_id: int, text: str) -> None:
        sent_messages.append((chat_id, text))

    async def fake_send_action(_chat_id: int, _action: str = "typing") -> None:
        return None

    today_dt = datetime.now()
    today_dd_mm = today_dt.strftime("%d/%m")
    today_iso = today_dt.strftime("%Y-%m-%d")

    monkeypatch.setattr(telegram, "send_telegram_message", fake_send_message)
    monkeypatch.setattr(telegram, "send_telegram_chat_action", fake_send_action)
    monkeypatch.setattr(
        telegram,
        "registra_liquidi",
        lambda quantita_ml, tipo="acqua", data=None, note="": (
            liquid_calls.append((quantita_ml, tipo))
            or {"status": "success", "id": "h1", "registrazione": {"quantita_ml": quantita_ml, "tipo": tipo}}
        ),
    )
    monkeypatch.setattr(
        telegram,
        "leggi_idratazione_giorno",
        lambda data=None: {
            "status": "success",
            "totale_ml": sum(q for q, _ in liquid_calls),
            "per_tipo": {"acqua": sum(q for q, t in liquid_calls if t == "acqua")},
        },
    )
    monkeypatch.setattr(
        telegram,
        "leggi_storico_allenamenti",
        lambda limite=5, tipo=None: {"status": "success", "allenamenti": []},
    )
    monkeypatch.setattr(
        telegram,
        "registra_pesata",
        lambda peso_kg, data=None, note="": (
            weight_calls.append((peso_kg, note))
            or {"status": "success", "id": "w1", "data": data or today_iso, "peso_kg": peso_kg, "note": note}
        ),
    )
    monkeypatch.setattr(
        telegram,
        "leggi_dieta",
        lambda usa_cache=True: {
            "status": "success",
            "contenuto": (
                "| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |\n"
                "| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |\n"
                f"| **{today_dd_mm}** | Lun | Riposo | 2.300 | 155 | Yogurt greco | 1 mela | Riso e pollo | Orata |\n"
            ),
        },
    )
    monkeypatch.setattr(
        telegram,
        "registra_pasto",
        lambda pasto, stato="fatto", consumato=None, data=None, note="", previsto="": (
            meal_calls.append((pasto, stato, previsto))
            or {"status": "success", "id": f"{today_iso}_{pasto}", "registrazione": {"stato": stato}}
        ),
    )
    monkeypatch.setattr(
        telegram,
        "leggi_pasti_giorno",
        lambda data=None: {
            "status": "success",
            "completati": len(meal_calls),
            "per_pasto": {p: {"pasto": p, "stato": st} for p, st, _ in meal_calls},
        },
    )

    mock_agent = AsyncMock(
        return_value={
            "session_id": "ai-sess-1",
            "reply": "Cena ribilanciata!",
            "author": "nutrition_agent",
            "tools_used": ["aggiorna_pasto_giorno"],
        }
    )
    monkeypatch.setattr(main.agent_client, "send_message", mock_agent)

    client = TestClient(main.app)
    headers = {"X-Telegram-Bot-Api-Secret-Token": "super-secret"}

    for msg_text in (
        "/acqua 500",
        "1,5 lt acqua",
        "/tisana 250",
        "/idratazione",
        "/peso 94.8 a digiuno",
        "colazione fatta",
        "/menu",
    ):
        r = client.post(
            "/api/telegram/webhook",
            headers=headers,
            json={"message": {"chat": {"id": 8001}, "from": {"id": 111222}, "text": msg_text}},
        )
        assert r.status_code == 200

    # Tutte le richieste deterministiche devono usare 0 chiamate LLM
    assert mock_agent.await_count == 0
    assert liquid_calls == [(500, "acqua"), (1500, "acqua"), (250, "tisana")]
    assert weight_calls == [(94.8, "a digiuno")]
    assert meal_calls == [("colazione", "fatto", "Yogurt greco")]
    assert "Totale oggi: 2250 / 2500 ml" in sent_messages[-4][1]
    assert "Pesata registrata: 94.8 kg" in sent_messages[-3][1]
    assert "Pasto 'colazione' segnato come fatto (1/4 completati oggi)." in sent_messages[-2][1]
    assert "Riso e pollo" in sent_messages[-1][1]

    # Una sostituzione complessa deve invece passare all'AI
    r_ai = client.post(
        "/api/telegram/webhook",
        headers=headers,
        json={
            "message": {
                "chat": {"id": 8001},
                "from": {"id": 111222},
                "text": "A pranzo ho mangiato pizza invece del riso, ribilancia la cena",
            }
        },
    )
    assert r_ai.status_code == 200
    assert mock_agent.await_count == 1
    assert sent_messages[-1] == (8001, "Cena ribilanciata!")
    telegram.clear_all_sessions()
