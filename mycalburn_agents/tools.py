import math
import os
import re
import time
from datetime import datetime, timedelta
from typing import Optional
from dotenv import load_dotenv
from google.cloud import firestore
from google.cloud import storage

load_dotenv()

def _resolve_project_id() -> str:
    """Restituisce il GCP project ID testuale (evitando numeri progetto iniettati dal runtime)."""
    explicit = os.getenv("FIRESTORE_PROJECT_ID", "").strip()
    if explicit:
        return explicit
    gcp_project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()
    if gcp_project and not gcp_project.isdecimal():
        return gcp_project
    return "mycalburn"


PROJECT_ID = _resolve_project_id()
BUCKET_NAME = os.getenv("DIET_BUCKET_NAME", "mycalburn-dieta")
DIET_FILE_NAME = os.getenv("DIET_FILE_NAME", "dieta.md")

PESO_MIN_KG = 30.0
PESO_MAX_KG = 300.0
DURATA_MIN_MINUTI = 1
DURATA_MAX_MINUTI = 1440
CALORIE_MIN = 1
CALORIE_MAX = 10000
LIMITE_MIN = 1
LIMITE_MAX = 100
DIETA_MIN_LENGTH = 50
GIORNI_SPESA_MIN = 1
GIORNI_SPESA_MAX = 31
LIQUIDI_MIN_ML = 10
LIQUIDI_MAX_ML = 5000
CAMPI_PASTO_MODIFICABILI: dict[str, int] = {
    "colazione": 5,
    "spuntini": 6,
    "pranzo": 7,
    "cena": 8,
}
STATI_PASTO_VALIDI = {"fatto", "sostituito", "saltato"}
NUOVI_GIORNI_MAX = 14
GIORNI_SETTIMANA_IT = ["Lun", "Mar", "Mer", "Gio", "Ven", "Sab", "Dom"]
ALLENAMENTO_DUPLICATO_TOLLERANZA_MIN = 5
ALLENAMENTO_DUPLICATO_TOLLERANZA_KCAL = 60


def valida_data(data: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Valida e normalizza una data opzionale in formato YYYY-MM-DD."""
    if data is None or (isinstance(data, str) and data.strip() == ""):
        return datetime.now().strftime("%Y-%m-%d"), None
    if not isinstance(data, str):
        return None, f"Formato data '{data}' non valido. Usa YYYY-MM-DD (es. 2026-12-10)."
    s = data.strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None, f"Formato data '{data}' non valido. Usa YYYY-MM-DD (es. 2026-12-10)."
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except ValueError:
        return None, f"Formato data '{data}' non valido. Usa YYYY-MM-DD (es. 2026-12-10)."
    return s, None


def valida_peso(peso_kg: float) -> Optional[str]:
    """Valida che il peso corporeo in kg sia un numero finito nell'intervallo plausibile."""
    if isinstance(peso_kg, bool) or not isinstance(peso_kg, (int, float)):
        return f"Valore peso ({peso_kg} kg) fuori intervallo plausibile."
    val = float(peso_kg)
    if not math.isfinite(val) or val <= PESO_MIN_KG or val >= PESO_MAX_KG:
        return f"Valore peso ({peso_kg} kg) fuori intervallo plausibile."
    return None


def valida_durata(durata_min: int) -> Optional[str]:
    """Valida che la durata dell'allenamento in minuti sia nell'intervallo consentito."""
    if isinstance(durata_min, bool) or not isinstance(durata_min, (int, float)):
        return f"Durata ({durata_min} min) non valida."
    val = float(durata_min)
    if not math.isfinite(val) or val < DURATA_MIN_MINUTI or val > DURATA_MAX_MINUTI:
        return f"Durata ({durata_min} min) non valida."
    return None


def valida_calorie(calorie_stimate: Optional[int]) -> Optional[str]:
    """Valida le calorie stimate opzionali di una sessione di allenamento."""
    if calorie_stimate is None:
        return None
    if isinstance(calorie_stimate, bool) or not isinstance(calorie_stimate, (int, float)):
        return f"Calorie stimate ({calorie_stimate} kcal) fuori intervallo plausibile."
    val = float(calorie_stimate)
    if not math.isfinite(val) or val < CALORIE_MIN or val > CALORIE_MAX:
        return f"Calorie stimate ({calorie_stimate} kcal) fuori intervallo plausibile."
    return None


def valida_limite(limite: int) -> Optional[str]:
    """Valida che il limite di record richiesti sia un intero nell'intervallo consentito."""
    if isinstance(limite, bool) or not isinstance(limite, int):
        return f"Limite ({limite}) non valido. Inserisci un intero tra {LIMITE_MIN} e {LIMITE_MAX}."
    if limite < LIMITE_MIN or limite > LIMITE_MAX:
        return f"Limite ({limite}) non valido. Inserisci un intero tra {LIMITE_MIN} e {LIMITE_MAX}."
    return None


def valida_aggiornamento_dieta(nuovo_contenuto: str, motivo_modifica: str) -> Optional[str]:
    """Valida che il contenuto della dieta non sia vuoto/troncato e che il motivo sia presente."""
    if not isinstance(nuovo_contenuto, str) or len(nuovo_contenuto.strip()) < DIETA_MIN_LENGTH:
        return (
            f"Contenuto dieta non valido o troppo corto (minimo {DIETA_MIN_LENGTH} caratteri) "
            "per evitare sovrascritture accidentali."
        )
    if not isinstance(motivo_modifica, str) or not motivo_modifica.strip():
        return "Specificare un 'motivo_modifica' non vuoto per aggiornare la dieta."
    return None


def _normalizza_pasto(pasto: str) -> tuple[Optional[str], Optional[str]]:
    """Normalizza e valida il nome di un pasto ('colazione', 'spuntini', 'pranzo', 'cena')."""
    if not isinstance(pasto, str) or not pasto.strip():
        return None, "Specificare il pasto ('colazione', 'spuntini', 'pranzo' o 'cena')."
    pasto_norm = pasto.strip().lower()
    if pasto_norm == "spuntino":
        pasto_norm = "spuntini"
    if pasto_norm not in CAMPI_PASTO_MODIFICABILI:
        return None, f"Pasto '{pasto}' non valido. Usa 'colazione', 'spuntini', 'pranzo' o 'cena'."
    return pasto_norm, None


def valida_aggiornamento_pasto(
    data: str,
    pasto: str,
    nuovo_testo: str,
    motivo_modifica: str,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Valida i parametri di aggiornamento di un singolo pasto nella tabella della dieta."""
    if not isinstance(data, str) or not data.strip():
        return None, None, "Specificare la data del pasto da modificare in formato YYYY-MM-DD."
    data_iso, err_data = valida_data(data)
    if err_data or data_iso is None:
        return None, None, err_data

    pasto_norm, err_pasto = _normalizza_pasto(pasto)
    if err_pasto or pasto_norm is None:
        return None, None, err_pasto

    if not isinstance(nuovo_testo, str) or len(nuovo_testo.strip()) < 3:
        return None, None, "Specificare il nuovo contenuto del pasto (minimo 3 caratteri)."
    if "|" in nuovo_testo or "\n" in nuovo_testo or "\r" in nuovo_testo:
        return None, None, "Il testo del pasto non può contenere il carattere '|' o interruzioni di riga."

    if not isinstance(motivo_modifica, str) or not motivo_modifica.strip():
        return None, None, "Specificare un 'motivo_modifica' non vuoto per aggiornare il pasto."
    return data_iso, pasto_norm, None


def valida_aggiornamento_target_giorno(
    data: str,
    attivita: str,
    kcal: str,
    proteine: str,
    motivo_modifica: str,
) -> tuple[Optional[str], Optional[str]]:
    """Valida i parametri per aggiornare attività prevista e target kcal/proteine di una giornata."""
    if not isinstance(data, str) or not data.strip():
        return None, "Specificare la data della giornata da aggiornare in formato YYYY-MM-DD."
    data_iso, err_data = valida_data(data)
    if err_data or data_iso is None:
        return None, err_data

    for field_name, val in (
        ("attivita", attivita),
        ("kcal", kcal),
        ("proteine", proteine),
        ("motivo_modifica", motivo_modifica),
    ):
        if not isinstance(val, str) or not val.strip():
            return None, f"Specificare un valore non vuoto per '{field_name}'."
        if "|" in val or "\n" in val or "\r" in val:
            return None, f"Il campo '{field_name}' non può contenere '|' o interruzioni di riga."

    return data_iso, None


def _normalize_cell_value(val: object) -> str:
    """Normalizza un campo stringa o numerico per una cella della tabella dieta."""
    if isinstance(val, bool):
        return ""
    if isinstance(val, (int, float)):
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            return ""
        return str(int(val)) if isinstance(val, int) or float(val).is_integer() else str(val)
    if isinstance(val, str):
        return val.strip()
    return ""


def valida_nuovi_giorni_menu(giorni_nuovi: object, motivo_modifica: str) -> Optional[str]:
    """Valida l'elenco di nuovi giorni da appendere in coda al piano alimentare."""
    if not isinstance(motivo_modifica, str) or not motivo_modifica.strip():
        return "Specificare il motivo dell'estensione del piano alimentare."
    if not isinstance(giorni_nuovi, list) or not (1 <= len(giorni_nuovi) <= NUOVI_GIORNI_MAX):
        return f"Fornire tra 1 e {NUOVI_GIORNI_MAX} giorni nuovi da aggiungere al menu."

    required_text_fields = ("attivita", "colazione", "spuntini", "pranzo", "cena")
    seen_dates: set[str] = set()
    for idx, entry in enumerate(giorni_nuovi, start=1):
        if not isinstance(entry, dict):
            return f"Elemento #{idx} di 'giorni_nuovi' deve essere un oggetto dizionario."
        raw_date = entry.get("data")
        if not isinstance(raw_date, str) or not raw_date.strip():
            return f"Elemento #{idx}: specificare 'data' in formato YYYY-MM-DD."
        data_iso, err_data = valida_data(raw_date)
        if err_data or data_iso is None:
            return f"Elemento #{idx}: {err_data}"
        if data_iso in seen_dates:
            return f"Data duplicata nei giorni nuovi: '{data_iso}'."
        seen_dates.add(data_iso)

        for field in required_text_fields + ("kcal", "proteine"):
            norm = _normalize_cell_value(entry.get(field))
            if not norm:
                return f"Elemento #{idx} ({data_iso}): campo '{field}' mancante o vuoto."
            if "|" in norm or "\n" in norm or "\r" in norm:
                return f"Elemento #{idx} ({data_iso}): '{field}' non può contenere '|' o interruzioni di riga."

    return None


def valida_registrazione_pasto(
    pasto: str,
    stato: str,
    consumato: Optional[str],
    data: Optional[str],
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """Valida i parametri di registrazione di un pasto consumato su Firestore."""
    data_iso, err_data = valida_data(data)
    if err_data or data_iso is None:
        return None, None, None, err_data

    pasto_norm, err_pasto = _normalizza_pasto(pasto)
    if err_pasto or pasto_norm is None:
        return None, None, None, err_pasto

    if not isinstance(stato, str) or not stato.strip():
        return None, None, None, "Specificare lo stato del pasto ('fatto', 'sostituito' o 'saltato')."
    stato_norm = stato.strip().lower()
    if stato_norm not in STATI_PASTO_VALIDI:
        return None, None, None, f"Stato pasto '{stato}' non valido. Usa 'fatto', 'sostituito' o 'saltato'."

    if stato_norm == "sostituito" and (not isinstance(consumato, str) or len(consumato.strip()) < 3):
        return None, None, None, "Specificare cosa hai mangiato in 'consumato' (minimo 3 caratteri) per i pasti sostituiti."

    return data_iso, pasto_norm, stato_norm, None


def valida_giorni_spesa(giorni: int) -> Optional[str]:
    """Valida che il numero di giorni per la lista della spesa sia un intero plausibile."""
    if isinstance(giorni, bool) or not isinstance(giorni, int):
        return f"Numero di giorni ({giorni}) non valido. Inserisci un intero tra {GIORNI_SPESA_MIN} e {GIORNI_SPESA_MAX}."
    if giorni < GIORNI_SPESA_MIN or giorni > GIORNI_SPESA_MAX:
        return f"Numero di giorni ({giorni}) non valido. Inserisci un intero tra {GIORNI_SPESA_MIN} e {GIORNI_SPESA_MAX}."
    return None


def valida_quantita_ml(quantita_ml: int) -> Optional[str]:
    """Valida che la quantità di liquidi in millilitri sia un intero nell'intervallo consentito."""
    if isinstance(quantita_ml, bool) or not isinstance(quantita_ml, (int, float)):
        return f"Quantità liquidi ({quantita_ml} ml) non valida. Inserisci tra {LIQUIDI_MIN_ML} e {LIQUIDI_MAX_ML} ml."
    val = float(quantita_ml)
    if not math.isfinite(val) or val < LIQUIDI_MIN_ML or val > LIQUIDI_MAX_ML:
        return f"Quantità liquidi ({quantita_ml} ml) non valida. Inserisci tra {LIQUIDI_MIN_ML} e {LIQUIDI_MAX_ML} ml."
    return None

# Client lazy-loaded per evitare errori all'import se le credenziali non sono ancora caricate
_db_client = None
_storage_client = None

DIET_CACHE_TTL_SECONDS = int(os.getenv("DIET_CACHE_TTL_SECONDS", "180"))
DIET_WRITE_TOOLS = {
    "aggiorna_dieta",
    "aggiorna_pasto_giorno",
    "aggiorna_target_giorno",
    "aggiungi_giorni_menu",
}
_diet_cache: dict[str, object] = {"content": None, "fetched_at": 0.0}


def invalida_cache_dieta() -> None:
    """Invalida la cache in memoria di `dieta.md` forzando la rilettura da Cloud Storage."""
    _diet_cache["content"] = None
    _diet_cache["fetched_at"] = 0.0


def _get_db() -> firestore.Client:
    global _db_client
    if _db_client is None:
        _db_client = firestore.Client(project=_resolve_project_id())
    return _db_client


def _get_storage() -> storage.Client:
    global _storage_client
    if _storage_client is None:
        _storage_client = storage.Client(project=_resolve_project_id())
    return _storage_client


# ==============================================================================
# TOOLS DIETA (Cloud Storage)
# ==============================================================================

def leggi_dieta(usa_cache: bool = True) -> dict:
    """Legge e restituisce il contenuto completo del piano alimentare (dieta e menu) dal bucket Cloud Storage.

    Args:
        usa_cache: Se True usa la cache in memoria entro il TTL configurato per ridurre letture GCS.

    Returns:
        dict: Stato dell'operazione e contenuto testuale della dieta.
    """
    if usa_cache and DIET_CACHE_TTL_SECONDS > 0:
        cached_content = _diet_cache.get("content")
        fetched_at = float(_diet_cache.get("fetched_at") or 0.0)
        if isinstance(cached_content, str) and (time.monotonic() - fetched_at) < DIET_CACHE_TTL_SECONDS:
            return {
                "status": "success",
                "file": DIET_FILE_NAME,
                "contenuto": cached_content,
                "cached": True,
            }

    try:
        client = _get_storage()
        bucket = client.bucket(BUCKET_NAME)
        blob = bucket.blob(DIET_FILE_NAME)
        if not blob.exists():
            return {
                "status": "error",
                "message": f"File '{DIET_FILE_NAME}' non trovato nel bucket '{BUCKET_NAME}'."
            }
        contenuto = blob.download_as_text(encoding="utf-8")
        _diet_cache["content"] = contenuto
        _diet_cache["fetched_at"] = time.monotonic()
        return {"status": "success", "file": DIET_FILE_NAME, "contenuto": contenuto, "cached": False}
    except Exception as e:
        return {"status": "error", "message": str(e)}


def aggiorna_dieta(nuovo_contenuto: str, motivo_modifica: str) -> dict:
    """Sovrascrive il file della dieta su Cloud Storage con una versione aggiornata, salvando prima una copia di backup.

    Args:
        nuovo_contenuto: Il testo completo aggiornato del menu/dieta in formato Markdown.
        motivo_modifica: Breve descrizione della modifica apportata (es. 'Sostituito pranzo mercoledì').

    Returns:
        dict: Stato dell'operazione e percorso dell'eventuale backup creato.
    """
    err = valida_aggiornamento_dieta(nuovo_contenuto, motivo_modifica)
    if err:
        return {"status": "error", "message": err}

    try:
        client = _get_storage()
        bucket = client.bucket(BUCKET_NAME)
        blob = bucket.blob(DIET_FILE_NAME)

        backup_name = None
        if blob.exists():
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            backup_name = f"backups/{timestamp}_{DIET_FILE_NAME}"
            bucket.copy_blob(blob, bucket, backup_name)

        blob.upload_from_string(nuovo_contenuto, content_type="text/markdown; charset=utf-8")
        _diet_cache["content"] = nuovo_contenuto
        _diet_cache["fetched_at"] = time.monotonic()
        return {
            "status": "success",
            "message": f"Dieta aggiornata ({motivo_modifica}).",
            "backup": backup_name
        }
    except Exception as e:
        invalida_cache_dieta()
        return {"status": "error", "message": str(e)}


# ==============================================================================
# TOOLS PESATE (Firestore: collezione 'pesate')
# ==============================================================================

def registra_pesata(peso_kg: float, data: Optional[str] = None, note: str = "") -> dict:
    """Registra una nuova pesata corporeo nel database Firestore.

    Args:
        peso_kg: Peso rilevato in chilogrammi (es. 96.4).
        data: Data della pesata in formato YYYY-MM-DD. Se omessa, usa la data odierna.
        note: Eventuali annotazioni (es. 'a digiuno', 'dopo allenamento').

    Returns:
        dict: Conferma del salvataggio con ID documento e dati registrati.
    """
    err_peso = valida_peso(peso_kg)
    if err_peso:
        return {"status": "error", "message": err_peso}

    data_effettiva, err_data = valida_data(data)
    if err_data:
        return {"status": "error", "message": err_data}

    record = {
        "data": data_effettiva,
        "peso_kg": round(float(peso_kg), 2),
        "note": note,
        "created_at": firestore.SERVER_TIMESTAMP,
    }
    doc_ref = _get_db().collection("pesate").document()
    doc_ref.set(record)
    return {
        "status": "success",
        "id": doc_ref.id,
        "data": data_effettiva,
        "peso_kg": record["peso_kg"],
        "note": note
    }


def leggi_storico_pesate(limite: int = 10) -> dict:
    """Recupera le ultime pesate registrate su Firestore ordinate dalla più recente.

    Args:
        limite: Numero massimo di pesate da recuperare (default 10).

    Returns:
        dict: Lista delle pesate trovate con data, peso_kg e note.
    """
    err_limite = valida_limite(limite)
    if err_limite:
        return {"status": "error", "message": err_limite}

    docs = (
        _get_db()
        .collection("pesate")
        .order_by("data", direction=firestore.Query.DESCENDING)
        .limit(limite)
        .stream()
    )
    risultati = []
    for doc in docs:
        item = doc.to_dict()
        item.pop("created_at", None)
        item["id"] = doc.id
        risultati.append(item)
    return {"status": "success", "count": len(risultati), "pesate": risultati}


# ==============================================================================
# TOOLS ALLENAMENTI (Firestore: collezione 'allenamenti')
# ==============================================================================

def is_allenamento_simile(
    esistente: dict,
    tipo_norm: str,
    durata_min: int,
    calorie_stimate: Optional[int],
) -> bool:
    """Verifica se un allenamento esistente coincide per tipo, durata (±5 min) ed eventuali kcal (±60)."""
    if not isinstance(esistente, dict):
        return False
    if str(esistente.get("tipo") or "").strip().lower() != tipo_norm:
        return False

    try:
        existing_durata = int(esistente.get("durata_min"))
    except (TypeError, ValueError):
        return False
    if abs(existing_durata - int(durata_min)) > ALLENAMENTO_DUPLICATO_TOLLERANZA_MIN:
        return False

    existing_kcal = esistente.get("calorie_stimate")
    if existing_kcal is not None and calorie_stimate is not None:
        try:
            if abs(int(existing_kcal) - int(calorie_stimate)) > ALLENAMENTO_DUPLICATO_TOLLERANZA_KCAL:
                return False
        except (TypeError, ValueError):
            pass
    return True


def registra_allenamento(
    tipo: str,
    durata_min: int,
    calorie_stimate: Optional[int] = None,
    data: Optional[str] = None,
    note: str = "",
    forza_duplicato: bool = False,
) -> dict:
    """Registra una sessione di allenamento nel database Firestore bloccando eventuali duplicati.

    Args:
        tipo: Tipologia di attività (es. 'bici indoor', 'escursione montagna', 'pesi', 'corsa').
        durata_min: Durata della sessione in minuti.
        calorie_stimate: Stima delle kcal bruciate, se disponibile.
        data: Data dell'allenamento in formato YYYY-MM-DD. Se omessa, usa la data odierna.
        note: Dettagli aggiuntivi (es. dislivello, watt medi, esercizi svolti).
        forza_duplicato: Se True consente di registrare anche una seconda sessione identica nello stesso giorno.

    Returns:
        dict: Conferma dell'inserimento con i dettagli dell'allenamento salvato oppure errore di duplicazione.
    """
    if not isinstance(tipo, str) or not tipo.strip():
        return {"status": "error", "message": "Specificare una tipologia di attività non vuota."}

    if not isinstance(forza_duplicato, bool):
        return {"status": "error", "message": "Il flag 'forza_duplicato' deve essere booleano."}

    err_durata = valida_durata(durata_min)
    if err_durata:
        return {"status": "error", "message": err_durata}

    err_calorie = valida_calorie(calorie_stimate)
    if err_calorie:
        return {"status": "error", "message": err_calorie}

    data_effettiva, err_data = valida_data(data)
    if err_data:
        return {"status": "error", "message": err_data}

    tipo_norm = tipo.strip().lower()
    durata_int = int(durata_min)
    kcal_int = int(calorie_stimate) if calorie_stimate is not None else None

    col = _get_db().collection("allenamenti")
    if not forza_duplicato:
        for doc in col.where("data", "==", data_effettiva).stream():
            existing = doc.to_dict()
            if isinstance(existing, dict) and is_allenamento_simile(
                existing, tipo_norm, durata_int, kcal_int
            ):
                existing_clean = {k: v for k, v in existing.items() if k != "created_at"}
                existing_durata = existing_clean.get("durata_min", durata_int)
                return {
                    "status": "error",
                    "duplicate": True,
                    "existing_id": doc.id,
                    "existing_allenamento": existing_clean,
                    "message": (
                        f"Allenamento duplicato bloccato: in data {data_effettiva} risulta già "
                        f"'{tipo_norm}' ({existing_durata} min, ID: {doc.id}). "
                        "Se hai svolto davvero una seconda sessione identica, confermalo con forza_duplicato=True."
                    ),
                }

    record = {
        "data": data_effettiva,
        "tipo": tipo_norm,
        "durata_min": durata_int,
        "calorie_stimate": kcal_int,
        "note": note,
        "created_at": firestore.SERVER_TIMESTAMP,
    }
    doc_ref = col.document()
    doc_ref.set(record)
    return {
        "status": "success",
        "id": doc_ref.id,
        "allenamento": {k: v for k, v in record.items() if k != "created_at"}
    }


def elimina_allenamento(allenamento_id: str) -> dict:
    """Elimina una sessione di allenamento da Firestore dato il suo ID documento.

    Args:
        allenamento_id: Identificativo del documento su collezione 'allenamenti'.

    Returns:
        dict: Esito dell'eliminazione (`deleted: True`) oppure errore se non trovato o ID non valido.
    """
    if not isinstance(allenamento_id, str) or not allenamento_id.strip() or "/" in allenamento_id:
        return {"status": "error", "message": "ID allenamento non valido."}

    clean_id = allenamento_id.strip()
    doc_ref = _get_db().collection("allenamenti").document(clean_id)
    if not doc_ref.get().exists:
        return {
            "status": "error",
            "not_found": True,
            "message": f"Allenamento '{clean_id}' non trovato.",
        }
    doc_ref.delete()
    return {"status": "success", "id": clean_id, "deleted": True}


def leggi_storico_allenamenti(limite: int = 15, tipo: Optional[str] = None) -> dict:
    """Recupera gli ultimi allenamenti registrati su Firestore, filtrabili per tipologia.

    Args:
        limite: Numero massimo di sessioni da restituire (default 15).
        tipo: Filtro opzionale sulla tipologia di attività (es. 'bici indoor', 'pesi').

    Returns:
        dict: Lista degli allenamenti trovati ordinati dal più recente.
    """
    err_limite = valida_limite(limite)
    if err_limite:
        return {"status": "error", "message": err_limite}

    query = _get_db().collection("allenamenti")
    if tipo:
        query = query.where("tipo", "==", tipo.strip().lower())
    docs = query.order_by("data", direction=firestore.Query.DESCENDING).limit(limite).stream()

    risultati = []
    for doc in docs:
        item = doc.to_dict()
        item.pop("created_at", None)
        item["id"] = doc.id
        risultati.append(item)
    return {"status": "success", "count": len(risultati), "allenamenti": risultati}


# ==============================================================================
# TOOLS SPESA (Estrazione menu multi-giorno da dieta.md)
# ==============================================================================

_DIET_ROW_PATTERN = re.compile(r"^\|\s*\*\*(\d{2}/\d{2})\*\*\s*\|")


def _parse_diet_rows(markdown: str) -> dict[str, dict[str, str]]:
    """Indicizza le righe giornaliere della tabella Markdown per chiave DD/MM."""
    rows: dict[str, dict[str, str]] = {}
    for line in markdown.splitlines():
        stripped = line.strip()
        match = _DIET_ROW_PATTERN.match(stripped)
        if not match:
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 9:
            continue
        day_key = match.group(1)
        rows[day_key] = {
            "data_dd_mm": day_key,
            "giorno": cells[1].replace("*", "").strip(),
            "attivita": cells[2],
            "kcal": cells[3],
            "proteine": cells[4],
            "colazione": cells[5],
            "spuntini": cells[6],
            "pranzo": cells[7],
            "cena": cells[8],
        }
    return rows


def _extract_regole_pratiche(markdown: str) -> str:
    """Estrae la sezione '## 3. Regole Pratiche' (es. condimenti e senza lattosio) se presente."""
    lines = markdown.splitlines()
    collecting = False
    collected: list[str] = []
    for line in lines:
        if line.strip().startswith("## 3."):
            collecting = True
            collected.append(line.strip())
            continue
        if collecting:
            if line.strip().startswith("## "):
                break
            collected.append(line)
    return "\n".join(collected).strip()


def leggi_menu_periodo(
    giorni: int,
    data_inizio: Optional[str] = None,
    includi_oggi: bool = True,
) -> dict:
    """Estrae dal piano alimentare i pasti previsti per i prossimi X giorni consecutivi per preparare la lista della spesa.

    Args:
        giorni: Numero di giorni da includere nella lista della spesa (tra 1 e 31).
        data_inizio: Data di partenza opzionale in formato YYYY-MM-DD. Se omessa, parte da oggi (o domani se includi_oggi=False).
        includi_oggi: Se True (default) e data_inizio è omessa, include la giornata odierna; se False parte da domani.

    Returns:
        dict: Elenco dei menu giornalieri trovati, eventuali date mancanti e regole pratiche (es. senza lattosio).
    """
    err_giorni = valida_giorni_spesa(giorni)
    if err_giorni:
        return {"status": "error", "message": err_giorni}

    start_str, err_data = valida_data(data_inizio)
    if err_data or start_str is None:
        return {"status": "error", "message": err_data}

    start_dt = datetime.strptime(start_str, "%Y-%m-%d")
    if data_inizio is None and not includi_oggi:
        start_dt = start_dt + timedelta(days=1)

    dieta_res = leggi_dieta()
    if dieta_res.get("status") != "success":
        return dieta_res

    markdown = dieta_res.get("contenuto", "")
    rows_by_day = _parse_diet_rows(markdown)

    menu_giorni: list[dict[str, str]] = []
    date_non_trovate: list[str] = []
    for offset in range(giorni):
        current_dt = start_dt + timedelta(days=offset)
        iso_date = current_dt.strftime("%Y-%m-%d")
        dd_mm = current_dt.strftime("%d/%m")
        row = rows_by_day.get(dd_mm)
        if row is not None:
            entry = dict(row)
            entry["data_iso"] = iso_date
            menu_giorni.append(entry)
        else:
            date_non_trovate.append(iso_date)

    end_dt = start_dt + timedelta(days=giorni - 1)
    return {
        "status": "success",
        "data_inizio": start_dt.strftime("%Y-%m-%d"),
        "data_fine": end_dt.strftime("%Y-%m-%d"),
        "giorni_richiesti": giorni,
        "giorni_trovati": len(menu_giorni),
        "menu_giorni": menu_giorni,
        "date_non_trovate": date_non_trovate,
        "regole_pratiche": _extract_regole_pratiche(markdown),
    }


# ==============================================================================
# TOOLS IDRATAZIONE (Firestore: collezione 'idratazione')
# ==============================================================================

def registra_liquidi(
    quantita_ml: int,
    tipo: str = "acqua",
    data: Optional[str] = None,
    note: str = "",
) -> dict:
    """Registra l'assunzione di liquidi (acqua, tisane, elettroliti) nel database Firestore.

    Args:
        quantita_ml: Quantità assunta in millilitri (es. 250 per un bicchiere/tazza, 750 per una borraccia).
        tipo: Tipologia di bevanda (es. 'acqua', 'tisana', 'tè verde', 'elettroliti').
        data: Data in formato YYYY-MM-DD. Se omessa, usa la data odierna.
        note: Eventuali dettagli (es. 'tisana arancia e cannella', 'durante rulli').

    Returns:
        dict: Conferma del salvataggio con ID documento e dettagli registrati.
    """
    err_ml = valida_quantita_ml(quantita_ml)
    if err_ml:
        return {"status": "error", "message": err_ml}

    if not isinstance(tipo, str) or not tipo.strip():
        return {"status": "error", "message": "Specificare una tipologia di bevanda non vuota (es. 'acqua', 'tisana')."}

    data_effettiva, err_data = valida_data(data)
    if err_data:
        return {"status": "error", "message": err_data}

    record = {
        "data": data_effettiva,
        "tipo": tipo.strip().lower(),
        "quantita_ml": int(quantita_ml),
        "note": note,
        "created_at": firestore.SERVER_TIMESTAMP,
    }
    doc_ref = _get_db().collection("idratazione").document()
    doc_ref.set(record)
    return {
        "status": "success",
        "id": doc_ref.id,
        "registrazione": {k: v for k, v in record.items() if k != "created_at"},
    }


def leggi_idratazione_giorno(data: Optional[str] = None) -> dict:
    """Recupera le registrazioni di idratazione di una giornata e calcola il totale per tipologia.

    Args:
        data: Data in formato YYYY-MM-DD. Se omessa, usa la data odierna.

    Returns:
        dict: Totale in millilitri/litri, riepilogo per tipologia e lista delle registrazioni del giorno.
    """
    data_effettiva, err_data = valida_data(data)
    if err_data or data_effettiva is None:
        return {"status": "error", "message": err_data}

    docs = (
        _get_db()
        .collection("idratazione")
        .where("data", "==", data_effettiva)
        .stream()
    )

    registrazioni: list[dict] = []
    totale_ml = 0
    per_tipo: dict[str, int] = {}
    for doc in docs:
        item = doc.to_dict()
        item.pop("created_at", None)
        item["id"] = doc.id
        ml = int(item.get("quantita_ml") or 0)
        bevanda = str(item.get("tipo") or "altro")
        totale_ml += ml
        per_tipo[bevanda] = per_tipo.get(bevanda, 0) + ml
        registrazioni.append(item)

    return {
        "status": "success",
        "data": data_effettiva,
        "totale_ml": totale_ml,
        "totale_litri": round(totale_ml / 1000, 2),
        "per_tipo": per_tipo,
        "count": len(registrazioni),
        "registrazioni": registrazioni,
    }


def aggiorna_pasto_giorno(
    data: str,
    pasto: str,
    nuovo_testo: str,
    motivo_modifica: str,
) -> dict:
    """Aggiorna solo un singolo pasto (colazione, spuntini, pranzo o cena) di una giornata nella dieta su Cloud Storage.

    Args:
        data: Data del giorno da modificare in formato YYYY-MM-DD (es. '2026-12-12').
        pasto: Nome del pasto da aggiornare ('colazione', 'spuntini', 'pranzo' o 'cena').
        nuovo_testo: Testo aggiornato della sola cella del pasto (senza '|' o newline).
        motivo_modifica: Breve descrizione della sostituzione apportata.

    Returns:
        dict: Stato dell'operazione, testo precedente/nuovo del pasto e percorso del backup creato.
    """
    data_iso, pasto_norm, err = valida_aggiornamento_pasto(data, pasto, nuovo_testo, motivo_modifica)
    if err or data_iso is None or pasto_norm is None:
        return {"status": "error", "message": err or "Parametri non validi."}

    dieta_res = leggi_dieta(usa_cache=False)
    if dieta_res.get("status") != "success":
        return dieta_res

    markdown = dieta_res.get("contenuto", "")
    dd_mm = datetime.strptime(data_iso, "%Y-%m-%d").strftime("%d/%m")
    col_idx = CAMPI_PASTO_MODIFICABILI[pasto_norm]
    nuovo_testo_pulito = nuovo_testo.strip()

    lines = markdown.splitlines()
    trovata = False
    vecchio_testo = ""
    nuove_righe: list[str] = []

    for line in lines:
        stripped = line.strip()
        match = _DIET_ROW_PATTERN.match(stripped)
        if not trovata and match and match.group(1) == dd_mm:
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if len(cells) < 9:
                return {
                    "status": "error",
                    "message": f"Formato riga tabella non valido per il giorno {data_iso} ({dd_mm}).",
                }
            vecchio_testo = cells[col_idx]
            cells[col_idx] = nuovo_testo_pulito
            nuove_righe.append("| " + " | ".join(cells) + " |")
            trovata = True
        else:
            nuove_righe.append(line)

    if not trovata:
        return {
            "status": "error",
            "message": f"Giorno {data_iso} ({dd_mm}) non trovato nella tabella del piano alimentare.",
        }

    nuovo_contenuto = "\n".join(nuove_righe)
    if markdown.endswith("\n"):
        nuovo_contenuto += "\n"

    save_res = aggiorna_dieta(nuovo_contenuto, motivo_modifica.strip())
    if save_res.get("status") != "success":
        return save_res

    return {
        "status": "success",
        "data": data_iso,
        "data_dd_mm": dd_mm,
        "pasto": pasto_norm,
        "vecchio_testo": vecchio_testo,
        "nuovo_testo": nuovo_testo_pulito,
        "motivo_modifica": motivo_modifica.strip(),
        "backup": save_res.get("backup"),
    }


def aggiorna_target_giorno(
    data: str,
    attivita: str,
    kcal: str,
    proteine: str,
    motivo_modifica: str,
) -> dict:
    """Aggiorna attività prevista, target kcal e grammi di proteine di una giornata nella tabella della dieta.

    Args:
        data: Data del giorno da aggiornare in formato YYYY-MM-DD (es. '2026-12-12').
        attivita: Nuova etichetta dell'attività della giornata (es. '**Pesi (45 min)**').
        kcal: Nuovo target calorico formattato (es. '2.550').
        proteine: Nuovo target proteico in grammi (es. '160').
        motivo_modifica: Breve descrizione della variazione (es. 'Pesi al posto di hiking').

    Returns:
        dict: Stato dell'operazione, target precedente/nuovo e percorso del backup creato.
    """
    data_iso, err = valida_aggiornamento_target_giorno(data, attivita, kcal, proteine, motivo_modifica)
    if err or data_iso is None:
        return {"status": "error", "message": err or "Parametri target non validi."}

    dieta_res = leggi_dieta(usa_cache=False)
    if dieta_res.get("status") != "success":
        return dieta_res

    markdown = dieta_res.get("contenuto", "")
    dd_mm = datetime.strptime(data_iso, "%Y-%m-%d").strftime("%d/%m")

    lines = markdown.splitlines()
    trovata = False
    vecchio_target: dict[str, str] = {}
    nuovo_target = {
        "attivita": attivita.strip(),
        "kcal": kcal.strip(),
        "proteine": proteine.strip(),
    }
    nuove_righe: list[str] = []

    for line in lines:
        stripped = line.strip()
        match = _DIET_ROW_PATTERN.match(stripped)
        if not trovata and match and match.group(1) == dd_mm:
            cells = [cell.strip() for cell in stripped.strip("|").split("|")]
            if len(cells) < 9:
                return {
                    "status": "error",
                    "message": f"Formato riga tabella non valido per il giorno {data_iso} ({dd_mm}).",
                }
            vecchio_target = {
                "attivita": cells[2],
                "kcal": cells[3],
                "proteine": cells[4],
            }
            cells[2] = nuovo_target["attivita"]
            cells[3] = nuovo_target["kcal"]
            cells[4] = nuovo_target["proteine"]
            nuove_righe.append("| " + " | ".join(cells) + " |")
            trovata = True
        else:
            nuove_righe.append(line)

    if not trovata:
        return {
            "status": "error",
            "message": f"Giorno {data_iso} ({dd_mm}) non trovato nella tabella del piano alimentare.",
        }

    nuovo_contenuto = "\n".join(nuove_righe)
    if markdown.endswith("\n"):
        nuovo_contenuto += "\n"

    save_res = aggiorna_dieta(nuovo_contenuto, motivo_modifica.strip())
    if save_res.get("status") != "success":
        return save_res

    return {
        "status": "success",
        "data": data_iso,
        "data_dd_mm": dd_mm,
        "vecchio_target": vecchio_target,
        "nuovo_target": nuovo_target,
        "motivo_modifica": motivo_modifica.strip(),
        "backup": save_res.get("backup"),
    }


# ==============================================================================
# TOOLS PASTI (Firestore: collezione 'pasti')
# ==============================================================================

def registra_pasto(
    pasto: str,
    stato: str = "fatto",
    consumato: Optional[str] = None,
    data: Optional[str] = None,
    note: str = "",
    previsto: str = "",
) -> dict:
    """Registra lo stato reale di un pasto ('fatto', 'sostituito' o 'saltato') su Firestore.

    Args:
        pasto: Nome del pasto ('colazione', 'spuntini', 'pranzo' o 'cena').
        stato: Stato del pasto: 'fatto' (come da piano), 'sostituito' o 'saltato'.
        consumato: Cosa è stato effettivamente mangiato (obbligatorio se stato='sostituito').
        data: Data in formato YYYY-MM-DD. Se omessa, usa la data odierna.
        note: Eventuali annotazioni (es. 'al ristorante', 'ribilanciata cena').
        previsto: Testo previsto dal piano alimentare per quel pasto, se disponibile.

    Returns:
        dict: Conferma del salvataggio con ID deterministico e dettagli registrati.
    """
    data_iso, pasto_norm, stato_norm, err = valida_registrazione_pasto(pasto, stato, consumato, data)
    if err or data_iso is None or pasto_norm is None or stato_norm is None:
        return {"status": "error", "message": err or "Parametri registrazione pasto non validi."}

    previsto_clean = (previsto or "").strip()
    consumato_clean = (consumato or "").strip()
    if not consumato_clean and stato_norm == "fatto":
        consumato_clean = previsto_clean

    doc_id = f"{data_iso}_{pasto_norm}"
    record = {
        "data": data_iso,
        "pasto": pasto_norm,
        "stato": stato_norm,
        "previsto": previsto_clean,
        "consumato": consumato_clean,
        "note": (note or "").strip(),
        "updated_at": firestore.SERVER_TIMESTAMP,
    }
    _get_db().collection("pasti").document(doc_id).set(record, merge=True)
    return {
        "status": "success",
        "id": doc_id,
        "registrazione": {k: v for k, v in record.items() if k != "updated_at"},
    }


def rimuovi_pasto(pasto: str, data: Optional[str] = None) -> dict:
    """Annulla la registrazione di un pasto per una specifica data su Firestore."""
    data_iso, err_data = valida_data(data)
    if err_data or data_iso is None:
        return {"status": "error", "message": err_data}

    pasto_norm, err_pasto = _normalizza_pasto(pasto)
    if err_pasto or pasto_norm is None:
        return {"status": "error", "message": err_pasto}

    doc_id = f"{data_iso}_{pasto_norm}"
    doc_ref = _get_db().collection("pasti").document(doc_id)
    existed = doc_ref.get().exists
    if existed:
        doc_ref.delete()
    return {"status": "success", "id": doc_id, "deleted": existed}


def leggi_pasti_giorno(data: Optional[str] = None) -> dict:
    """Recupera lo stato dei 4 pasti registrati per una giornata su Firestore.

    Args:
        data: Data in formato YYYY-MM-DD. Se omessa, usa la data odierna.

    Returns:
        dict: Stato aggregato ('completati', 'fatti', 'sostituiti', 'saltati') e mappa 'per_pasto'.
    """
    data_effettiva, err_data = valida_data(data)
    if err_data or data_effettiva is None:
        return {"status": "error", "message": err_data}

    docs = (
        _get_db()
        .collection("pasti")
        .where("data", "==", data_effettiva)
        .stream()
    )

    registrazioni: list[dict] = []
    per_pasto: dict[str, dict] = {}
    fatti = 0
    sostituiti = 0
    saltati = 0

    for doc in docs:
        item = doc.to_dict()
        item.pop("updated_at", None)
        item["id"] = doc.id
        pasto_key = str(item.get("pasto") or "").strip().lower()
        stato_val = str(item.get("stato") or "").strip().lower()
        if stato_val == "fatto":
            fatti += 1
        elif stato_val == "sostituito":
            sostituiti += 1
        elif stato_val == "saltato":
            saltati += 1
        if pasto_key:
            per_pasto[pasto_key] = item
        registrazioni.append(item)

    return {
        "status": "success",
        "data": data_effettiva,
        "completati": fatti + sostituiti,
        "totale_pasti": len(CAMPI_PASTO_MODIFICABILI),
        "fatti": fatti,
        "sostituiti": sostituiti,
        "saltati": saltati,
        "per_pasto": per_pasto,
        "registrazioni": registrazioni,
    }


def _resolve_diet_dates(dd_mm_keys: list[str], oggi_dt: datetime) -> list[datetime]:
    """Risolve una sequenza ordinata di chiavi DD/MM in date complete gestendo il cambio anno."""
    parsed_pairs: list[tuple[int, int]] = []
    for key in dd_mm_keys:
        try:
            day_str, month_str = key.split("/", 1)
            parsed_pairs.append((int(month_str), int(day_str)))
        except (ValueError, AttributeError):
            continue
    if not parsed_pairs:
        return []

    today_date = oggi_dt.date()
    candidates: list[list[datetime]] = []
    for base_year in (today_date.year - 1, today_date.year, today_date.year + 1):
        seq: list[datetime] = []
        cur_year = base_year
        prev_md: Optional[tuple[int, int]] = None
        valid = True
        for month, day in parsed_pairs:
            if prev_md is not None and (month, day) < prev_md:
                cur_year += 1
            try:
                seq.append(datetime(cur_year, month, day))
            except ValueError:
                valid = False
                break
            prev_md = (month, day)
        if valid and seq:
            candidates.append(seq)

    if not candidates:
        return []

    for seq in candidates:
        if seq[0].date() <= today_date <= seq[-1].date():
            return seq
    return min(candidates, key=lambda seq: abs((seq[-1].date() - today_date).days))


def calcola_copertura_dieta(markdown: str, oggi: Optional[str] = None) -> dict:
    """Calcola l'intervallo di date coperto dal piano alimentare e i giorni rimanenti.

    Args:
        markdown: Contenuto testuale di `dieta.md`.
        oggi: Data di riferimento opzionale YYYY-MM-DD (default: oggi).

    Returns:
        dict: Stato copertura con `totale_giorni`, `prima_data`, `ultima_data`,
        `giorni_rimanenti`, `in_scadenza`, `scaduto` e `prossima_data_consigliata`.
    """
    oggi_iso, err = valida_data(oggi)
    oggi_dt = datetime.strptime(oggi_iso, "%Y-%m-%d") if (not err and oggi_iso) else datetime.now()
    rows_by_day = _parse_diet_rows(markdown or "")
    dates = _resolve_diet_dates(list(rows_by_day.keys()), oggi_dt)
    if not dates:
        return {
            "totale_giorni": 0,
            "prima_data": None,
            "ultima_data": None,
            "giorni_rimanenti": 0,
            "in_scadenza": True,
            "scaduto": True,
            "prossima_data_consigliata": oggi_dt.strftime("%Y-%m-%d"),
        }

    prima_dt = dates[0]
    ultima_dt = dates[-1]
    giorni_rimanenti = (ultima_dt.date() - oggi_dt.date()).days
    prossima_dt = ultima_dt + timedelta(days=1) if ultima_dt.date() >= oggi_dt.date() else oggi_dt
    return {
        "totale_giorni": len(dates),
        "prima_data": prima_dt.strftime("%Y-%m-%d"),
        "ultima_data": ultima_dt.strftime("%Y-%m-%d"),
        "giorni_rimanenti": giorni_rimanenti,
        "in_scadenza": giorni_rimanenti <= 5,
        "scaduto": giorni_rimanenti < 0,
        "prossima_data_consigliata": prossima_dt.strftime("%Y-%m-%d"),
    }


def aggiungi_giorni_menu(
    giorni_nuovi: list[dict],
    motivo_modifica: str,
    titolo_sezione: Optional[str] = None,
) -> dict:
    """Appende una nuova sezione settimanale di giorni in coda al calendario di `dieta.md`.

    Args:
        giorni_nuovi: Lista di 1-14 dizionari con chiavi `data` (YYYY-MM-DD), `attivita`,
            `kcal`, `proteine`, `colazione`, `spuntini`, `pranzo`, `cena`.
        motivo_modifica: Motivo sintetico dell'estensione del piano.
        titolo_sezione: Titolo opzionale della sezione Markdown (es. 'Settimana 6 (dal 11/01 al 17/01)').

    Returns:
        dict: Esito dell'aggiornamento con backup creato, date aggiunte e nuova copertura piano.
    """
    err = valida_nuovi_giorni_menu(giorni_nuovi, motivo_modifica)
    if err:
        return {"status": "error", "message": err}

    dieta_res = leggi_dieta(usa_cache=False)
    if dieta_res.get("status") != "success":
        return dieta_res

    markdown = dieta_res.get("contenuto", "")
    existing_rows = _parse_diet_rows(markdown)

    normalized_items: list[tuple[datetime, str, dict[str, str]]] = []
    for item in giorni_nuovi:
        data_iso, err_data = valida_data(str(item["data"]))
        if err_data or data_iso is None:
            return {"status": "error", "message": err_data or "Data non valida."}
        dt = datetime.strptime(data_iso, "%Y-%m-%d")
        dd_mm = dt.strftime("%d/%m")
        if dd_mm in existing_rows:
            return {
                "status": "error",
                "message": f"La data {data_iso} ({dd_mm}) è già presente nel piano alimentare.",
            }
        normalized_items.append(
            (
                dt,
                data_iso,
                {
                    "dd_mm": dd_mm,
                    "giorno": GIORNI_SETTIMANA_IT[dt.weekday()],
                    "attivita": _normalize_cell_value(item["attivita"]),
                    "kcal": _normalize_cell_value(item["kcal"]),
                    "proteine": _normalize_cell_value(item["proteine"]),
                    "colazione": _normalize_cell_value(item["colazione"]),
                    "spuntini": _normalize_cell_value(item["spuntini"]),
                    "pranzo": _normalize_cell_value(item["pranzo"]),
                    "cena": _normalize_cell_value(item["cena"]),
                },
            )
        )

    normalized_items.sort(key=lambda pair: pair[0])
    first_dd_mm = normalized_items[0][2]["dd_mm"]
    last_dd_mm = normalized_items[-1][2]["dd_mm"]

    if isinstance(titolo_sezione, str) and titolo_sezione.strip():
        clean_title = titolo_sezione.strip().lstrip("#").strip()
        heading = f"### {clean_title}"
    else:
        week_nums = [int(m.group(1)) for m in re.finditer(r"^###\s+Settimana\s+(\d+)\b", markdown, re.MULTILINE)]
        next_week = (max(week_nums) + 1) if week_nums else 1
        range_label = first_dd_mm if first_dd_mm == last_dd_mm else f"dal {first_dd_mm} al {last_dd_mm}"
        heading = f"### Settimana {next_week} ({range_label})"

    table_lines = [
        heading,
        "",
        "| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |",
        "| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |",
    ]
    for _, _, row in normalized_items:
        table_lines.append(
            f"| **{row['dd_mm']}** | {row['giorno']} | {row['attivita']} | {row['kcal']} | {row['proteine']} "
            f"| {row['colazione']} | {row['spuntini']} | {row['pranzo']} | {row['cena']} |"
        )
    table_lines.extend(["", "---"])
    section_block = "\n".join(table_lines)

    lines = markdown.splitlines()
    regole_idx = next((idx for idx, line in enumerate(lines) if line.strip().startswith("## 3.")), None)
    if regole_idx is not None:
        before_block = "\n".join(lines[:regole_idx]).rstrip()
        after_block = "\n".join(lines[regole_idx:]).lstrip()
        nuovo_contenuto = f"{before_block}\n\n{section_block}\n\n{after_block}\n"
    else:
        base = markdown.rstrip()
        nuovo_contenuto = f"{base}\n\n{section_block}\n" if base else f"{section_block}\n"

    save_res = aggiorna_dieta(nuovo_contenuto, motivo_modifica)
    if save_res.get("status") != "success":
        return save_res

    return {
        "status": "success",
        "giorni_aggiunti": len(normalized_items),
        "date_aggiunte": [iso for _, iso, _ in normalized_items],
        "titolo_sezione": heading.removeprefix("### ").strip(),
        "copertura": calcola_copertura_dieta(nuovo_contenuto),
        "backup": save_res.get("backup"),
    }
