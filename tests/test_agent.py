import inspect
from types import SimpleNamespace

from google.adk.models import Gemini
from google.adk.tools import preload_memory

from mycalburn_agents import agent, tools


def _make_tool(name: str):
    return SimpleNamespace(name=name)


def _make_context(agent_name: str = "test_agent", state: dict | None = None):
    return SimpleNamespace(agent_name=agent_name, state={} if state is None else state)


def test_root_agent_and_subagents_topology():
    assert agent.MODEL_ID == "gemini-3.8-flash"
    assert agent.FAST_MODEL_ID == "gemini-3.5-flash-lite"
    assert isinstance(agent.MODEL, Gemini)
    assert isinstance(agent.FAST_MODEL, Gemini)
    assert agent.MODEL.model == agent.MODEL_ID
    assert agent.FAST_MODEL.model == agent.FAST_MODEL_ID
    assert agent.MODEL.client_kwargs["location"] == agent.MODEL_LOCATION
    assert agent.FAST_MODEL.client_kwargs["location"] == agent.MODEL_LOCATION
    assert agent.FAST_GEN_CONFIG.thinking_config.thinking_budget == 0
    assert agent.root_agent.name == "mycalburn_orchestrator"
    assert agent.root_agent.model is agent.FAST_MODEL
    assert agent.root_agent.generate_content_config is agent.FAST_GEN_CONFIG

    sub_names = [sub.name for sub in agent.root_agent.sub_agents]
    assert sub_names == [
        "tracker_agent",
        "nutrition_agent",
        "coach_agent",
        "shopping_agent",
        "hydration_agent",
    ]

    assert agent.root_agent.after_agent_callback is agent.salva_sessione_in_memoria
    assert preload_memory not in agent.root_agent.tools

    expected_models = {
        "tracker_agent": agent.FAST_MODEL,
        "nutrition_agent": agent.MODEL,
        "coach_agent": agent.MODEL,
        "shopping_agent": agent.FAST_MODEL,
        "hydration_agent": agent.FAST_MODEL,
    }
    for sub in agent.root_agent.sub_agents:
        assert sub.model is expected_models[sub.name]
        assert sub.before_tool_callback is agent.guardrail_before_tool
        assert sub.after_tool_callback is agent.aggiorna_stato_after_tool
        assert sub.after_agent_callback is None
        if expected_models[sub.name] is agent.FAST_MODEL:
            assert sub.generate_content_config is agent.FAST_GEN_CONFIG

    assert agent.tracker_agent.output_key == "ultimo_tracking"
    assert agent.nutrition_agent.output_key == "ultima_proposta_dieta"
    assert agent.coach_agent.output_key == "ultimo_consiglio_coach"
    assert agent.shopping_agent.output_key == "ultima_lista_spesa"
    assert agent.hydration_agent.output_key == "ultima_idratazione"


def test_subagents_tools_binding():
    assert agent.tracker_agent.tools == [
        tools.leggi_menu_periodo,
        tools.leggi_dieta,
        tools.registra_pasto,
        tools.leggi_pasti_giorno,
        tools.registra_pesata,
        tools.leggi_storico_pesate,
        tools.registra_allenamento,
        tools.leggi_storico_allenamenti,
    ]
    assert agent.nutrition_agent.tools == [
        tools.leggi_menu_periodo,
        tools.aggiorna_pasto_giorno,
        tools.aggiorna_target_giorno,
        tools.aggiungi_giorni_menu,
        tools.registra_pasto,
        tools.leggi_pasti_giorno,
        tools.leggi_storico_allenamenti,
        tools.leggi_storico_pesate,
        tools.leggi_dieta,
        tools.aggiorna_dieta,
        preload_memory,
    ]
    assert agent.coach_agent.tools == [
        tools.leggi_storico_allenamenti,
        tools.leggi_storico_pesate,
        tools.leggi_pasti_giorno,
        tools.leggi_dieta,
        preload_memory,
    ]
    assert agent.shopping_agent.tools == [
        tools.leggi_menu_periodo,
        tools.leggi_dieta,
    ]
    assert agent.hydration_agent.tools == [
        tools.registra_liquidi,
        tools.leggi_idratazione_giorno,
        tools.leggi_storico_allenamenti,
    ]


def test_all_tools_have_docstrings_and_dict_return_annotation():
    tool_funcs = [
        tools.leggi_dieta,
        tools.aggiorna_dieta,
        tools.aggiorna_pasto_giorno,
        tools.registra_pesata,
        tools.leggi_storico_pesate,
        tools.registra_allenamento,
        tools.leggi_storico_allenamenti,
        tools.leggi_menu_periodo,
        tools.registra_liquidi,
        tools.leggi_idratazione_giorno,
        tools.registra_pasto,
        tools.leggi_pasti_giorno,
        tools.aggiorna_target_giorno,
    ]
    for fn in tool_funcs:
        assert fn.__doc__ and fn.__doc__.strip(), f"{fn.__name__} missing docstring"
        sig = inspect.signature(fn)
        assert sig.return_annotation is dict, f"{fn.__name__} must return dict"


def test_guardrail_blocks_aggiorna_dieta_before_reading():
    ctx = _make_context("nutrition_agent")
    menu_valido = "# Menu Completo\nColazione: Yogurt greco 200g, granola 40g e frutti di bosco."

    res = agent.guardrail_before_tool(
        _make_tool("aggiorna_dieta"),
        {"nuovo_contenuto": menu_valido, "motivo_modifica": "Aggiornamento"},
        ctx,
    )

    assert res is not None
    assert res["status"] == "error"
    assert "leggi_dieta" in res["message"]


def test_after_tool_sets_dieta_letta_only_on_success():
    ctx = _make_context("nutrition_agent")

    agent.aggiorna_stato_after_tool(
        _make_tool("leggi_dieta"), {}, ctx, {"status": "error", "message": "not found"}
    )
    assert "dieta_letta" not in ctx.state

    agent.aggiorna_stato_after_tool(
        _make_tool("leggi_dieta"), {}, ctx, {"status": "success", "contenuto": "..."}
    )
    assert ctx.state["dieta_letta"] is True

    ctx_period = _make_context("tracker_agent")
    agent.aggiorna_stato_after_tool(
        _make_tool("leggi_menu_periodo"), {"giorni": 1}, ctx_period, {"status": "success", "menu_giorni": []}
    )
    assert ctx_period.state["dieta_letta"] is True


def test_guardrail_allows_valid_aggiorna_dieta_after_reading_and_blocks_short():
    ctx = _make_context("nutrition_agent", state={"dieta_letta": True})
    menu_valido = "# Menu Completo\nColazione: Yogurt greco 200g, granola 40g e frutti di bosco."

    ok = agent.guardrail_before_tool(
        _make_tool("aggiorna_dieta"),
        {"nuovo_contenuto": menu_valido, "motivo_modifica": "Sostituito pranzo"},
        ctx,
    )
    assert ok is None

    blocked = agent.guardrail_before_tool(
        _make_tool("aggiorna_dieta"),
        {"nuovo_contenuto": "# Corto", "motivo_modifica": "Sostituito pranzo"},
        ctx,
    )
    assert blocked is not None
    assert blocked["status"] == "error"
    assert "troppo corto" in blocked["message"]


def test_guardrail_registra_pesata_and_allenamento_validation():
    ctx = _make_context("tracker_agent")

    assert (
        agent.guardrail_before_tool(
            _make_tool("registra_pesata"),
            {"peso_kg": 95.5, "data": "2026-12-11"},
            ctx,
        )
        is None
    )

    bad_weight = agent.guardrail_before_tool(
        _make_tool("registra_pesata"),
        {"peso_kg": 400.0},
        ctx,
    )
    assert bad_weight["status"] == "error"

    bad_date = agent.guardrail_before_tool(
        _make_tool("registra_pesata"),
        {"peso_kg": 95.5, "data": "11/12/2026"},
        ctx,
    )
    assert bad_date["status"] == "error"

    assert (
        agent.guardrail_before_tool(
            _make_tool("registra_allenamento"),
            {"tipo": "bici indoor", "durata_min": 45, "calorie_stimate": 420, "data": "2026-12-11"},
            ctx,
        )
        is None
    )

    bad_cal = agent.guardrail_before_tool(
        _make_tool("registra_allenamento"),
        {"tipo": "bici indoor", "durata_min": 45, "calorie_stimate": -50},
        ctx,
    )
    assert bad_cal["status"] == "error"

    bad_dur = agent.guardrail_before_tool(
        _make_tool("registra_allenamento"),
        {"tipo": "bici indoor", "durata_min": 2000},
        ctx,
    )
    assert bad_dur["status"] == "error"

    assert (
        agent.guardrail_before_tool(
            _make_tool("registra_allenamento"),
            {"tipo": "pesi", "durata_min": 35, "forza_duplicato": True},
            ctx,
        )
        is None
    )

    bad_dup_flag = agent.guardrail_before_tool(
        _make_tool("registra_allenamento"),
        {"tipo": "pesi", "durata_min": 35, "forza_duplicato": "yes"},
        ctx,
    )
    assert bad_dup_flag["status"] == "error"


def test_guardrail_leggi_menu_periodo_validation():
    ctx = _make_context("shopping_agent")

    assert (
        agent.guardrail_before_tool(
            _make_tool("leggi_menu_periodo"),
            {"giorni": 5, "data_inizio": "2026-12-11"},
            ctx,
        )
        is None
    )

    bad_days = agent.guardrail_before_tool(
        _make_tool("leggi_menu_periodo"),
        {"giorni": 0},
        ctx,
    )
    assert bad_days["status"] == "error"
    assert "Numero di giorni" in bad_days["message"]

    bad_date = agent.guardrail_before_tool(
        _make_tool("leggi_menu_periodo"),
        {"giorni": 5, "data_inizio": "11/12/2026"},
        ctx,
    )
    assert bad_date["status"] == "error"
    assert "Formato data" in bad_date["message"]


def test_guardrail_hydration_tools_validation():
    ctx = _make_context("hydration_agent")

    assert (
        agent.guardrail_before_tool(
            _make_tool("registra_liquidi"),
            {"quantita_ml": 500, "tipo": "acqua", "data": "2026-12-11"},
            ctx,
        )
        is None
    )

    bad_ml = agent.guardrail_before_tool(
        _make_tool("registra_liquidi"),
        {"quantita_ml": 9999, "tipo": "acqua"},
        ctx,
    )
    assert bad_ml["status"] == "error"
    assert "Quantità liquidi" in bad_ml["message"]

    bad_tipo = agent.guardrail_before_tool(
        _make_tool("registra_liquidi"),
        {"quantita_ml": 250, "tipo": ""},
        ctx,
    )
    assert bad_tipo["status"] == "error"

    bad_read_date = agent.guardrail_before_tool(
        _make_tool("leggi_idratazione_giorno"),
        {"data": "11/12/2026"},
        ctx,
    )
    assert bad_read_date["status"] == "error"
    assert "Formato data" in bad_read_date["message"]


def test_guardrail_aggiorna_pasto_giorno_validation():
    ctx_unread = _make_context("nutrition_agent")
    blocked_unread = agent.guardrail_before_tool(
        _make_tool("aggiorna_pasto_giorno"),
        {
            "data": "2026-12-12",
            "pasto": "pranzo",
            "nuovo_testo": "Pasta e tonno",
            "motivo_modifica": "Sostituzione pranzo",
        },
        ctx_unread,
    )
    assert blocked_unread is not None
    assert blocked_unread["status"] == "error"

    ctx_read = _make_context("nutrition_agent", state={"dieta_letta": True})
    ok = agent.guardrail_before_tool(
        _make_tool("aggiorna_pasto_giorno"),
        {
            "data": "2026-12-12",
            "pasto": "pranzo",
            "nuovo_testo": "Pasta integrale e tonno",
            "motivo_modifica": "Sostituzione pranzo",
        },
        ctx_read,
    )
    assert ok is None

    bad_meal = agent.guardrail_before_tool(
        _make_tool("aggiorna_pasto_giorno"),
        {
            "data": "2026-12-12",
            "pasto": "dolce",
            "nuovo_testo": "Pasta e tonno",
            "motivo_modifica": "Test",
        },
        ctx_read,
    )
    assert bad_meal["status"] == "error"

    bad_pipe = agent.guardrail_before_tool(
        _make_tool("aggiorna_pasto_giorno"),
        {
            "data": "2026-12-12",
            "pasto": "pranzo",
            "nuovo_testo": "Pasta | tonno",
            "motivo_modifica": "Test",
        },
        ctx_read,
    )
    assert bad_pipe["status"] == "error"


def test_guardrail_pasti_tools_validation():
    ctx = _make_context("tracker_agent")
    assert (
        agent.guardrail_before_tool(
            _make_tool("registra_pasto"),
            {"pasto": "colazione", "stato": "fatto", "data": "2026-12-12"},
            ctx,
        )
        is None
    )
    bad_stato = agent.guardrail_before_tool(
        _make_tool("registra_pasto"),
        {"pasto": "pranzo", "stato": "altro"},
        ctx,
    )
    assert bad_stato["status"] == "error"

    bad_sub = agent.guardrail_before_tool(
        _make_tool("registra_pasto"),
        {"pasto": "pranzo", "stato": "sostituito", "consumato": ""},
        ctx,
    )
    assert bad_sub["status"] == "error"

    bad_read = agent.guardrail_before_tool(
        _make_tool("leggi_pasti_giorno"),
        {"data": "12/12/2026"},
        ctx,
    )
    assert bad_read["status"] == "error"


def test_guardrail_aggiorna_target_giorno_validation():
    ctx_unread = _make_context("nutrition_agent")
    blocked = agent.guardrail_before_tool(
        _make_tool("aggiorna_target_giorno"),
        {
            "data": "2026-12-12",
            "attivita": "**Pesi**",
            "kcal": "2.550",
            "proteine": "165",
            "motivo_modifica": "Pesi al posto di hiking",
        },
        ctx_unread,
    )
    assert blocked["status"] == "error"

    ctx_read = _make_context("nutrition_agent", state={"dieta_letta": True})
    assert (
        agent.guardrail_before_tool(
            _make_tool("aggiorna_target_giorno"),
            {
                "data": "2026-12-12",
                "attivita": "**Pesi**",
                "kcal": "2.550",
                "proteine": "165",
                "motivo_modifica": "Pesi al posto di hiking",
            },
            ctx_read,
        )
        is None
    )

    bad_pipe = agent.guardrail_before_tool(
        _make_tool("aggiorna_target_giorno"),
        {
            "data": "2026-12-12",
            "attivita": "Pesi | gym",
            "kcal": "2.550",
            "proteine": "165",
            "motivo_modifica": "Test",
        },
        ctx_read,
    )
    assert bad_pipe["status"] == "error"


def test_guardrail_aggiungi_giorni_menu_validation():
    sample_day = {
        "data": "2027-01-11",
        "attivita": "Riposo",
        "kcal": "2.300",
        "proteine": "155",
        "colazione": "Yogurt senza lattosio",
        "spuntini": "1 mela",
        "pranzo": "Riso e pollo",
        "cena": "Merluzzo e verdure",
    }

    ctx_unread = _make_context("nutrition_agent")
    blocked = agent.guardrail_before_tool(
        _make_tool("aggiungi_giorni_menu"),
        {"giorni_nuovi": [sample_day], "motivo_modifica": "Settimana 6"},
        ctx_unread,
    )
    assert blocked["status"] == "error"

    ctx_read = _make_context("nutrition_agent", state={"dieta_letta": True})
    assert (
        agent.guardrail_before_tool(
            _make_tool("aggiungi_giorni_menu"),
            {"giorni_nuovi": [sample_day], "motivo_modifica": "Settimana 6"},
            ctx_read,
        )
        is None
    )

    bad_empty = agent.guardrail_before_tool(
        _make_tool("aggiungi_giorni_menu"),
        {"giorni_nuovi": [], "motivo_modifica": "Settimana 6"},
        ctx_read,
    )
    assert bad_empty["status"] == "error"

    bad_pipe = agent.guardrail_before_tool(
        _make_tool("aggiungi_giorni_menu"),
        {"giorni_nuovi": [dict(sample_day, pranzo="Riso | pollo")], "motivo_modifica": "Test"},
        ctx_read,
    )
    assert bad_pipe["status"] == "error"

    nutrition_tool_names = {getattr(t, "__name__", str(t)) for t in agent.nutrition_agent.tools}
    assert "aggiungi_giorni_menu" in nutrition_tool_names
    assert "leggi_storico_pesate" in nutrition_tool_names
