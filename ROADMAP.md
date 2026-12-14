Progetto multi-agente su Google Cloud (`MyCalBurn`) basato su **Agent Development Kit (ADK)**, strutturato secondo le best practice della certificazione **Professional Agentic Architect**.

## Obiettivi del Sistema
1. **Consultazione & Tracking (`tracker_agent`):** Leggere la dieta attuale, registrare pesate ed esercizi/allenamenti su Firestore, interrogare lo storico.
2. **Gestione Menu (`nutrition_agent`):** Proporre variazioni, sostituzioni e aggiornamenti al piano alimentare rispettando il target calorico e i vincoli nutrizionali.
3. **Analisi & Coaching (`coach_agent`):** Analizzare la frequenza e il carico degli allenamenti in relazione all'andamento del peso per suggerire le prossime sessioni.
4. **Lista della Spesa (`shopping_agent`):** Estrarre i pasti previsti per i prossimi X giorni e generare la lista della spesa aggregata per categorie.
5. **Idratazione (`hydration_agent`):** Registrare acqua, tisane e liquidi assunti su Firestore e monitorare l'obiettivo giornaliero.
6. **Orchestrazione (`mycalburn_orchestrator`):** Agente radice che smista le richieste ai sub-agenti specializzati e gestisce lo stato condiviso di sessione.

---

## Fasi di Lavoro

### Fase 1: Setup Ambiente Locale & Cloud (Completata)
- [x] Creazione progetto GCP `MyCalBurn`
- [x] Abilitazione API GCP (`aiplatform`, `firestore`, `run`, `drive`, `cloudbuild`) e creazione database Firestore (Native mode)
- [x] Setup directory `$HOME/Development/GoogleCloud/MyCalBurn` e virtual environment Python (`.venv`)
- [x] Installazione `google-adk` e dipendenze GCP (`google-cloud-firestore`, `google-cloud-storage`, ecc.)
- [x] Autenticazione ADC (`gcloud auth application-default login`)
- [x] Configurazione regole di progetto per Antigravity (`GEMINI.md`)

### Fase 2: Struttura Dati & Tooling (Firestore + Menu) (Completata)
- [x] Definizione schema collezioni Firestore e Cloud Storage:
  - `pesate`: `{ data, peso_kg, note }`
  - `allenamenti`: `{ data, tipo, durata_min, calorie_stimate, note }`
  - `idratazione`: `{ data, tipo, quantita_ml, note }`
  - `pasti`: `{ data, pasto, stato, previsto, consumato, note }` (ID deterministico `{data}_{pasto}`)
  - `dieta.md` su Cloud Storage (`mycalburn-dieta`) con cache TTL in memoria (180s) e backup automatici con Lifecycle Rule (eliminazione dopo 30 giorni)
- [x] Implementazione e test unitario dei Python Tools (funzioni tipizzate con docstring chiare per ADK)
- [ ] *(Opzionale / Exam track)* Esporre Firestore tramite **MCP Toolbox for Databases**

### Fase 3: Architettura Multi-Agente con Google ADK (Completata)
- [x] Creazione package `mycalburn_agents/` con `agent.py`
- [x] Implementazione sub-agente `tracker_agent` (lettura mirata menu con `leggi_menu_periodo` + registrazione pasti fatti/saltati, pesate e allenamenti)
- [x] Implementazione sub-agente `nutrition_agent` (lettura mirata con `leggi_menu_periodo`, modifica singole celle con `aggiorna_pasto_giorno`, adeguamento target con `aggiorna_target_giorno` su cambio sport, ribilanciamento automatico del pasto successivo su cambio pasto ed estensione progressiva del piano con `aggiungi_giorni_menu`)
- [x] Implementazione sub-agente `coach_agent` (analisi trend peso + carico allenamenti)
- [x] Implementazione sub-agente `shopping_agent` (lista della spesa aggregata per i prossimi X giorni con `leggi_menu_periodo`)
- [x] Implementazione sub-agente `hydration_agent` (registrazione acqua/tisane e target giornaliero su Firestore `idratazione`)
- [x] Implementazione `mycalburn_orchestrator` con delega tramite `sub_agents` e stato condiviso (`output_key` sui sub-agenti)
- [x] Test locale tramite `adk web` e model tiering su location `eu` (`gemini-3.5-flash-lite` con `thinking_budget=0` su orchestratore/tracker/shopping/hydration, `gemini-3.8-flash` su `nutrition_agent` e `coach_agent`)

### Fase 4: Memoria, Guardrails & Valutazione (Completata)
- [x] Configurazione memoria persistente tra sessioni:
  - [x] Persistenza locale SQLite (`SqliteSessionService` + `SqliteMemoryService` in `mycalburn_agents/memory.py`, `preload_memory` e `after_agent_callback` in `agent.py`)
  - [x] Persistenza gestita su GCP (**Vertex AI Agent Engine Sessions / Memory Bank** su `europe-west8`, ID `<AGENT_ENGINE_ID>`) con callback salvataggio deduplicato sul solo `root_agent` e auto-rotazione giornaliera / ogni 12 turni
- [x] Creazione dataset di test (`eval_set_1.evalset.json` + `eval_config.json`) e valutazione traiettorie con `adk eval`
- [x] Aggiunta validazioni/guardrails sugli input (validatori su peso, durata, calorie, date, limiti, anti-troncamento dieta, guardrail anti-duplicazione allenamenti con `is_allenamento_simile` ed `elimina_allenamento`, e ADK `before_tool_callback` / `after_tool_callback`)

### Fase 5: Deploy & Osservabilità su Google Cloud (Completata)
- [x] Abilitazione tracing delle chiamate multi-agente su **Cloud Trace** (`observability.py` + `adk web --otel_to_cloud`)
- [x] Deploy su **Vertex AI Agent Engine** (`projects/<PROJECT_NUMBER>/locations/europe-west8/reasoningEngines/<AGENT_ENGINE_ID>`, `--otel_to_cloud`, `min_instances: 0`, `cpu: 1`, `memory: 2Gi`) con permessi IAM least-privilege (`roles/datastore.user` su Firestore e `roles/storage.objectUser` su `gs://mycalburn-dieta`)
- [x] Collegamento interfaccia client (`webapp/` FastAPI + Google Auth + layout sito web con hero banner, card visuali pasti, immagini custom, favicon/PWA, temi Chiaro/Scuro, navigazione menu multi-giorno, modifica diretta pasti a 0 AI con `PATCH /api/menu/pasto`, banner scadenza/estensione piano con `calcola_copertura_dieta`, form rapido a 3 tab + chat su Agent Engine deployata su Cloud Run: `https://<cloud-run-service>.run.app`)
- [x] Integrazione Bot **Telegram** a costo zero tramite webhook (`POST /api/telegram/webhook` in `webapp/telegram.py`) con fast-path deterministico a 0 token per `/menu`, `/acqua`, `/tisana`, `/peso`, `/fatto`, `/saltato` e delega AI ad Agent Engine per sostituzioni/coaching condividendo sessioni e Memory Bank
- [x] Integrazione **Suunto → Strava → MyCalBurn** (`webapp/strava.py` con OAuth2 + refresh automatico, webhook `/api/strava/webhook`, sync manuale e notifica Telegram)
