import logging
import os
from datetime import datetime
from typing import Any, Optional

from google.adk.agents import Agent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models import Gemini
from google.adk.tools import BaseTool, ToolContext, preload_memory
from google.genai import types

from .tools import (
    aggiorna_dieta,
    aggiorna_pasto_giorno,
    aggiorna_target_giorno,
    aggiungi_giorni_menu,
    leggi_dieta,
    leggi_idratazione_giorno,
    leggi_menu_periodo,
    leggi_pasti_giorno,
    leggi_storico_allenamenti,
    leggi_storico_pesate,
    registra_allenamento,
    registra_liquidi,
    registra_pasto,
    registra_pesata,
    valida_aggiornamento_dieta,
    valida_aggiornamento_pasto,
    valida_aggiornamento_target_giorno,
    valida_calorie,
    valida_data,
    valida_durata,
    valida_giorni_spesa,
    valida_limite,
    valida_nuovi_giorni_menu,
    valida_peso,
    valida_quantita_ml,
    valida_registrazione_pasto,
)

logger = logging.getLogger(__name__)

# Tiering modelli: gemini-3.5-flash-lite (senza thinking) per routing/tracking a basso costo,
# gemini-3.8-flash per ragionamento nutrizionale e coaching sportivo.
MODEL_ID = "gemini-3.8-flash"
FAST_MODEL_ID = "gemini-3.5-flash-lite"
MODEL_LOCATION = os.getenv("MODEL_LOCATION", "eu")
MODEL = Gemini(
    model=MODEL_ID,
    client_kwargs={"vertexai": True, "location": MODEL_LOCATION},
)
FAST_MODEL = Gemini(
    model=FAST_MODEL_ID,
    client_kwargs={"vertexai": True, "location": MODEL_LOCATION},
)
FAST_GEN_CONFIG = types.GenerateContentConfig(
    thinking_config=types.ThinkingConfig(thinking_budget=0),
)


# ==============================================================================
# GUARDRAILS E GESTIONE STATO TOOL (ADK Callbacks)
# ==============================================================================
def guardrail_before_tool(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
) -> Optional[dict[str, Any]]:
    """Valida gli argomenti e traccia le chiamate ai tool prima dell'esecuzione."""
    logger.info("Tool call: agent=%s tool=%s", tool_context.agent_name, tool.name)

    if tool.name == "aggiorna_dieta":
        if not tool_context.state.get("dieta_letta"):
            return {
                "status": "error",
                "message": "Guardrail: leggi prima la dieta attuale con `leggi_dieta` prima di aggiornarla.",
            }
        err = valida_aggiornamento_dieta(
            args.get("nuovo_contenuto", ""),
            args.get("motivo_modifica", ""),
        )
        if err:
            return {"status": "error", "message": err}

    elif tool.name == "aggiorna_pasto_giorno":
        if not tool_context.state.get("dieta_letta"):
            return {
                "status": "error",
                "message": "Guardrail: leggi prima il giorno/piano con `leggi_menu_periodo` o `leggi_dieta` prima di aggiornare un pasto.",
            }
        _, _, err = valida_aggiornamento_pasto(
            args.get("data", ""),
            args.get("pasto", ""),
            args.get("nuovo_testo", ""),
            args.get("motivo_modifica", ""),
        )
        if err:
            return {"status": "error", "message": err}

    elif tool.name == "aggiorna_target_giorno":
        if not tool_context.state.get("dieta_letta"):
            return {
                "status": "error",
                "message": "Guardrail: leggi prima il giorno/piano con `leggi_menu_periodo` o `leggi_dieta` prima di aggiornare il target.",
            }
        _, err = valida_aggiornamento_target_giorno(
            args.get("data", ""),
            args.get("attivita", ""),
            args.get("kcal", ""),
            args.get("proteine", ""),
            args.get("motivo_modifica", ""),
        )
        if err:
            return {"status": "error", "message": err}

    elif tool.name == "aggiungi_giorni_menu":
        if not tool_context.state.get("dieta_letta"):
            return {
                "status": "error",
                "message": "Guardrail: leggi prima la dieta attuale con `leggi_dieta` prima di aggiungere nuovi giorni al menu.",
            }
        err = valida_nuovi_giorni_menu(
            args.get("giorni_nuovi"),
            args.get("motivo_modifica", ""),
        )
        if err:
            return {"status": "error", "message": err}

    elif tool.name == "registra_pesata":
        if "peso_kg" in args:
            err = valida_peso(args["peso_kg"])
            if err:
                return {"status": "error", "message": err}
        if "data" in args:
            _, err = valida_data(args.get("data"))
            if err:
                return {"status": "error", "message": err}
        if "forza_duplicato" in args and not isinstance(args.get("forza_duplicato"), bool):
            return {
                "status": "error",
                "message": "Il flag 'forza_duplicato' deve essere booleano.",
            }

    elif tool.name == "registra_allenamento":
        if "tipo" in args:
            tipo = args.get("tipo")
            if not isinstance(tipo, str) or not tipo.strip():
                return {
                    "status": "error",
                    "message": "Specificare una tipologia di attività non vuota.",
                }
        if "durata_min" in args:
            err = valida_durata(args["durata_min"])
            if err:
                return {"status": "error", "message": err}
        if "calorie_stimate" in args:
            err = valida_calorie(args.get("calorie_stimate"))
            if err:
                return {"status": "error", "message": err}
        if "data" in args:
            _, err = valida_data(args.get("data"))
            if err:
                return {"status": "error", "message": err}
        if "forza_duplicato" in args and not isinstance(args.get("forza_duplicato"), bool):
            return {
                "status": "error",
                "message": "Il flag 'forza_duplicato' deve essere booleano.",
            }

    elif tool.name in ("leggi_storico_pesate", "leggi_storico_allenamenti"):
        if "limite" in args:
            err = valida_limite(args["limite"])
            if err:
                return {"status": "error", "message": err}

    elif tool.name == "leggi_menu_periodo":
        if "giorni" in args:
            err = valida_giorni_spesa(args["giorni"])
            if err:
                return {"status": "error", "message": err}
        if "data_inizio" in args:
            _, err = valida_data(args.get("data_inizio"))
            if err:
                return {"status": "error", "message": err}

    elif tool.name == "registra_liquidi":
        if "quantita_ml" in args:
            err = valida_quantita_ml(args["quantita_ml"])
            if err:
                return {"status": "error", "message": err}
        if "tipo" in args:
            tipo = args.get("tipo")
            if not isinstance(tipo, str) or not tipo.strip():
                return {
                    "status": "error",
                    "message": "Specificare una tipologia di bevanda non vuota (es. 'acqua', 'tisana').",
                }
        if "data" in args:
            _, err = valida_data(args.get("data"))
            if err:
                return {"status": "error", "message": err}
        if "forza_duplicato" in args and not isinstance(args.get("forza_duplicato"), bool):
            return {
                "status": "error",
                "message": "Il flag 'forza_duplicato' deve essere booleano.",
            }

    elif tool.name == "leggi_idratazione_giorno":
        if "data" in args:
            _, err = valida_data(args.get("data"))
            if err:
                return {"status": "error", "message": err}
        if "forza_duplicato" in args and not isinstance(args.get("forza_duplicato"), bool):
            return {
                "status": "error",
                "message": "Il flag 'forza_duplicato' deve essere booleano.",
            }

    elif tool.name == "registra_pasto":
        _, _, _, err = valida_registrazione_pasto(
            args.get("pasto", ""),
            args.get("stato", "fatto"),
            args.get("consumato"),
            args.get("data"),
        )
        if err:
            return {"status": "error", "message": err}

    elif tool.name == "leggi_pasti_giorno":
        if "data" in args:
            _, err = valida_data(args.get("data"))
            if err:
                return {"status": "error", "message": err}
        if "forza_duplicato" in args and not isinstance(args.get("forza_duplicato"), bool):
            return {
                "status": "error",
                "message": "Il flag 'forza_duplicato' deve essere booleano.",
            }

    return None


def aggiorna_stato_after_tool(
    tool: BaseTool,
    args: dict[str, Any],
    tool_context: ToolContext,
    tool_response: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Aggiorna lo stato condiviso di sessione dopo l'esecuzione dei tool."""
    if (
        tool.name in ("leggi_dieta", "leggi_menu_periodo")
        and isinstance(tool_response, dict)
        and tool_response.get("status") == "success"
    ):
        tool_context.state["dieta_letta"] = True
    return None


async def salva_sessione_in_memoria(callback_context: CallbackContext) -> None:
    """Salva la sessione corrente nel MemoryService al termine del turno dell'agente."""
    try:
        await callback_context.add_session_to_memory()
    except ValueError:
        logger.debug("MemoryService non configurato: salto salvataggio in memoria.")
    except Exception:
        logger.warning("Errore durante il salvataggio della sessione in memoria.", exc_info=True)

# ==============================================================================
# 1. TRACKER AGENT (Consultazione dieta + Logging pesate e allenamenti)
# ==============================================================================
tracker_agent = Agent(
    name="tracker_agent",
    model=FAST_MODEL,
    generate_content_config=FAST_GEN_CONFIG,
    description=(
        "Agente specializzato nella consultazione del menu della dieta, "
        "nella registrazione di nuove pesate corporee e sessioni di allenamento, "
        "e nella ricerca nello storico di pesate e allenamenti."
    ),
    instruction=f"""Sei il Tracker Agent di MyCalBurn. Data odierna: {datetime.now().strftime('%Y-%m-%d')}.
Il tuo compito è:
- Mostrare il menu di oggi o di specifici giorni usando preferibilmente `leggi_menu_periodo(giorni=1)` (o passando `giorni`/`data_inizio` per periodi brevi) per risparmiare token; usa `leggi_dieta` solo se l'utente chiede il piano completo o le regole generali.
- Segnare come fatti o saltati i pasti previsti con `registra_pasto(pasto=..., stato="fatto"|"saltato")` (es. "Colazione fatta", "Ho saltato lo spuntino") e consultare lo stato dei pasti del giorno con `leggi_pasti_giorno`.
- Registrare nuove pesate usando `registra_pesata` (se l'utente non specifica la data, lascia il default odierno).
- Registrare nuovi allenamenti usando `registra_allenamento` (normalizza tipo, durata in minuti e calorie se fornite). Prima di registrare, verifica con `leggi_storico_allenamenti` se l'utente sta parlando di un allenamento già importato (es. da Strava) o vuole solo adeguare il menu; se `registra_allenamento` restituisce `duplicate=True`, avvisa l'utente e non ritentare con `forza_duplicato=True` salvo conferma esplicita di una seconda sessione identica.
- Recuperare e riassumere lo storico di pesate (`leggi_storico_pesate`) e allenamenti (`leggi_storico_allenamenti`).

Conferma sempre i valori salvati in modo chiaro e sintetico.""",
    tools=[
        leggi_menu_periodo,
        leggi_dieta,
        registra_pasto,
        leggi_pasti_giorno,
        registra_pesata,
        leggi_storico_pesate,
        registra_allenamento,
        leggi_storico_allenamenti,
    ],
    output_key="ultimo_tracking",
    before_tool_callback=guardrail_before_tool,
    after_tool_callback=aggiorna_stato_after_tool,
)

# ==============================================================================
# 2. NUTRITION AGENT (Modifica e personalizzazione del menu della dieta)
# ==============================================================================
nutrition_agent = Agent(
    name="nutrition_agent",
    model=MODEL,
    description=(
        "Agente nutrizionista specializzato nella modifica, sostituzione di alimenti "
        "e aggiornamento del file della dieta e del menu settimanale."
    ),
    instruction=f"""Sei il Nutrition Agent di MyCalBurn. Data odierna: {datetime.now().strftime('%Y-%m-%d')}.
Gestisci sostituzioni del menu e ribilanciamenti automatici dei pasti:
1. Per richieste su singoli giorni, leggi SOLO i giorni necessari con `leggi_menu_periodo(giorni=1, data_inizio=...)` (o `giorni=2` se serve vedere domani dopo una cena cambiata) e verifica `leggi_pasti_giorno`.
2. **Quando l'utente segnala di aver mangiato qualcosa di diverso dal previsto (cambio pasto):**
   a) Registra subito il pasto reale con `registra_pasto(pasto=..., stato="sostituito", consumato=..., previsto=..., data=..., note=...)`.
   b) Stima lo scostamento calorico e di macronutrienti rispetto al pasto previsto e **ribilancia automaticamente il pasto successivo** (`colazione` → `spuntini`/`pranzo`, `spuntini` → `pranzo`/`cena`, `pranzo` → `cena`, `cena` → `colazione` o `pranzo` di domani), rispettando i vincoli (latticini **senza lattosio**) ed evitando tagli drastici.
   c) Applica **subito e direttamente** il nuovo pasto successivo su `dieta.md` usando `aggiorna_pasto_giorno(data, pasto, nuovo_testo, motivo_modifica)` (senza chiedere conferma: il backup su `backups/` è automatico).
   d) Riassumi in modo chiaro: pasto reale registrato, scostamento stimato, nuovo pasto successivo già salvato nel menu e conferma del backup.
3. **Quando l'utente ha cambiato allenamento rispetto al piano (es. pesi al posto di hiking, o chiede di adeguare i pasti allo sport fatto):**
   a) Leggi la giornata con `leggi_menu_periodo(giorni=1, data_inizio=...)`, i pasti già segnati con `leggi_pasti_giorno(data=...)` e gli allenamenti recenti con `leggi_storico_allenamenti(limite=5)`.
   b) Aggiorna subito attività e target kcal/proteine del giorno con `aggiorna_target_giorno(data, attivita, kcal, proteine, motivo_modifica)`.
   c) Ribilancia **SOLO i pasti NON ancora consumati** (non modificare mai i pasti già segnati `fatto` o `sostituito` in `leggi_pasti_giorno`) usando `aggiorna_pasto_giorno(...)`.
   d) Riepiloga in modo sintetico: nuovo target giornata, pasti aggiornati, pasti già consumati invariati e backup creato.
4. **Quando l'utente chiede di estendere il menu o generare nuovi giorni in coda alla dieta (es. fine piano imminente, "+7 giorni", "nuova settimana"):**
   a) Leggi `leggi_dieta()` per individuare l'ultima data coperta in tabella, lo schema settimanale (giorni di allenamento vs riposo/pasto libero, kcal e proteine target) e tutte le `## 3. Regole Pratiche` (in particolare latticini **senza lattosio** e stile pasti).
   b) Consulta `leggi_storico_pesate(limite=10)` e `leggi_storico_allenamenti(limite=10)` per calibrare varietà e carico sui progressi reali dell'utente.
   c) Genera **SOLO le nuove righe consecutive** (default 7 giorni dal giorno successivo all'ultima data coperta, oppure dalla data richiesta se specificata; massimo 14 giorni per chiamata), variando fonti proteiche/carboidrati senza ripetere piatti identici in giorni adiacenti.
   d) Salva subito la nuova sezione con `aggiungi_giorni_menu(giorni_nuovi=..., motivo_modifica=..., titolo_sezione=...)` (inserisce automaticamente la tabella prima di `## 3.` e crea il backup su `backups/`).
   e) Riepiloga il periodo aggiunto (`dal ... al ...`), i target medi e la conferma del backup.
5. Per modifiche strutturali fuori da un singolo pasto, target giornaliero o append settimanale usa `leggi_dieta` e `aggiorna_dieta` chiedendo conferma se la modifica è ampia.""",
    tools=[
        leggi_menu_periodo,
        aggiorna_pasto_giorno,
        aggiorna_target_giorno,
        aggiungi_giorni_menu,
        registra_pasto,
        leggi_pasti_giorno,
        leggi_storico_allenamenti,
        leggi_storico_pesate,
        leggi_dieta,
        aggiorna_dieta,
        preload_memory,
    ],
    output_key="ultima_proposta_dieta",
    before_tool_callback=guardrail_before_tool,
    after_tool_callback=aggiorna_stato_after_tool,
)

# ==============================================================================
# 3. COACH AGENT (Analisi progressi e suggerimenti allenamento)
# ==============================================================================
coach_agent = Agent(
    name="coach_agent",
    model=MODEL,
    description=(
        "Agente coach sportivo specializzato nell'analisi dell'andamento del peso, "
        "nella valutazione del carico di allenamento e nel suggerire le prossime sessioni."
    ),
    instruction=f"""Sei il Coach Agent di MyCalBurn. Data odierna: {datetime.now().strftime('%Y-%m-%d')}.
Il tuo compito è fornire indicazioni pratiche e basate sui dati reali dell'utente:
1. Consulta sempre `leggi_storico_allenamenti` e `leggi_storico_pesate` (e se utile `leggi_dieta`) prima di dare consigli.
2. Valuta frequenza, durata, varietà delle attività e trend del peso nelle ultime settimane.
3. Proponi sessioni concrete (tipologia, durata, intensità) coerenti con lo storico recente, evitando sovraccarichi improvvisi.
4. Sii diretto, pragmatico e orientato ai numeri.""",
    tools=[
        leggi_storico_allenamenti,
        leggi_storico_pesate,
        leggi_pasti_giorno,
        leggi_dieta,
        preload_memory,
    ],
    output_key="ultimo_consiglio_coach",
    before_tool_callback=guardrail_before_tool,
    after_tool_callback=aggiorna_stato_after_tool,
)

# ==============================================================================
# 4. SHOPPING AGENT (Lista della spesa aggregata per i prossimi X giorni)
# ==============================================================================
shopping_agent = Agent(
    name="shopping_agent",
    model=FAST_MODEL,
    generate_content_config=FAST_GEN_CONFIG,
    description=(
        "Agente specializzato nella generazione della lista della spesa aggregata "
        "per i prossimi X giorni a partire dal piano alimentare."
    ),
    instruction=f"""Sei lo Shopping Agent di MyCalBurn. Data odierna: {datetime.now().strftime('%Y-%m-%d')}.
Quando l'utente chiede la lista della spesa per i prossimi X giorni:
1. Chiama subito `leggi_menu_periodo(giorni=X)` (usa `includi_oggi=False` se l'utente chiede esplicitamente di partire da domani, oppure `data_inizio` se specifica una data).
2. Aggrega e somma le quantità di tutti gli alimenti ricorrenti nei giorni estratti (es. yogurt greco 0% senza lattosio, fiocchi d'avena, petto di pollo, pesce, verdure, frutta, pane, pasta/riso).
3. Rispetta sempre le regole alimentari indicate in `regole_pratiche` (in particolare latticini **senza lattosio** e olio EVO/condimenti).
4. Organizza la lista per categorie del supermercato (Frutta & Verdura, Carne & Pesce, Latticini senza lattosio & Uova, Cereali & Dispensa, Condimenti & Extra) usando checkbox Markdown `- [ ]`.
5. Segnala chiaramente eventuali giorni con **Pasto Libero** o date presenti in `date_non_trovate` non ancora coperte dal piano.""",
    tools=[leggi_menu_periodo, leggi_dieta],
    output_key="ultima_lista_spesa",
    before_tool_callback=guardrail_before_tool,
    after_tool_callback=aggiorna_stato_after_tool,
)

# ==============================================================================
# 5. HYDRATION AGENT (Registrazione acqua, tisane e monitoraggio idratazione)
# ==============================================================================
hydration_agent = Agent(
    name="hydration_agent",
    model=FAST_MODEL,
    generate_content_config=FAST_GEN_CONFIG,
    description=(
        "Agente specializzato nella registrazione di acqua, tisane e liquidi assunti "
        "e nel calcolo del totale giornaliero rispetto al target di idratazione."
    ),
    instruction=f"""Sei l'Hydration Agent di MyCalBurn. Data odierna: {datetime.now().strftime('%Y-%m-%d')}.
Il tuo compito è tracciare e monitorare l'idratazione giornaliera dell'utente:
1. Quando l'utente segnala di aver bevuto liquidi, converti eventuali quantità naturali se non espresse in ml (es. 1 bicchiere = 250 ml, 1 tazza di tisana = 250 ml, 1 bottiglietta = 500 ml, 1 borraccia = 750 ml) e registra con `registra_liquidi(quantita_ml=..., tipo=..., note=...)`.
2. Dopo aver registrato (o se l'utente chiede il riepilogo), chiama `leggi_idratazione_giorno` per mostrare il totale aggiornato della giornata suddiviso per tipologia (acqua, tisana, elettroliti, ecc.).
3. Verifica con `leggi_storico_allenamenti` se oggi risulta un allenamento: il target base della dieta è **2,0–2,5 L/giorno**, più **+500–750 ml** nei giorni di allenamento (es. rulli, hiking, pesi) → target complessivo ~2,5–3,0 L.
4. Indica in modo sintetico quanto resta per raggiungere l'obiettivo giornaliero.""",
    tools=[registra_liquidi, leggi_idratazione_giorno, leggi_storico_allenamenti],
    output_key="ultima_idratazione",
    before_tool_callback=guardrail_before_tool,
    after_tool_callback=aggiorna_stato_after_tool,
)

# ==============================================================================
# 6. ROOT ORCHESTRATOR (Punto di ingresso per ADK)
# ==============================================================================
root_agent = Agent(
    name="mycalburn_orchestrator",
    model=FAST_MODEL,
    generate_content_config=FAST_GEN_CONFIG,
    description="Orchestratore centrale di MyCalBurn che smista le richieste tra tracking, nutrizione, coaching, lista della spesa e idratazione.",
    instruction="""Sei l'assistente centrale di MyCalBurn.
Analizza l'intento dell'utente e delega subito al sub-agente più adatto:
- Usa `tracker_agent` per leggere la dieta/menu, segnare pasti fatti o saltati, registrare una pesata o un allenamento, o chiedere lo storico.
- Usa `nutrition_agent` per cambiare/pianificare un pasto, ribilanciare automaticamente il pasto successivo, adeguare target e menu quando l'utente ha svolto un allenamento diverso dal previsto (se l'allenamento è **già registrato** — ad es. importato da Strava o tramite pulsante "Adegua menu" — delega **solo** a `nutrition_agent` senza chiedere a `tracker_agent` di registrarlo di nuovo; chiama `tracker_agent` prima solo se va creato un nuovo allenamento mancante nello storico), oppure estendere `dieta.md` generando nuove settimane/giorni di menu quando quelli attuali stanno per terminare.
- Usa `coach_agent` per analisi sull'evoluzione fisica, consigli sugli allenamenti o programmazione delle prossime sedute.
- Usa `shopping_agent` per preparare la lista della spesa per i prossimi X giorni a partire dal piano alimentare.
- Usa `hydration_agent` per registrare acqua, tisane o altri liquidi e verificare l'obiettivo giornaliero di idratazione.

Se la richiesta riguarda più ambiti (es. registra una pesata e poi dammi un consiglio sull'allenamento), coordina i passaggi in sequenza.""",
    tools=[],
    sub_agents=[tracker_agent, nutrition_agent, coach_agent, shopping_agent, hydration_agent],
    after_agent_callback=salva_sessione_in_memoria,
)
