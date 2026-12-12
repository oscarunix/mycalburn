import re
from unittest.mock import MagicMock

import pytest
from google.cloud import firestore

from mycalburn_agents import tools


def _make_doc(doc_id: str, data: dict) -> MagicMock:
    """Create a mock Firestore document snapshot."""
    doc = MagicMock()
    doc.id = doc_id
    doc.to_dict.return_value = dict(data)
    return doc


# ==============================================================================
# TOOLS DIETA (Cloud Storage)
# ==============================================================================


def test_leggi_dieta_success(monkeypatch):
    mock_storage = MagicMock()
    mock_bucket = mock_storage.bucket.return_value
    mock_blob = mock_bucket.blob.return_value
    mock_blob.exists.return_value = True
    mock_blob.download_as_text.return_value = "# Menu Settimanale\nColazione: Avena"
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    res = tools.leggi_dieta()

    assert res["status"] == "success"
    assert res["file"] == tools.DIET_FILE_NAME
    assert "Avena" in res["contenuto"]
    mock_storage.bucket.assert_called_once_with(tools.BUCKET_NAME)
    mock_bucket.blob.assert_called_once_with(tools.DIET_FILE_NAME)
    mock_blob.download_as_text.assert_called_once_with(encoding="utf-8")


def test_leggi_dieta_missing_blob(monkeypatch):
    mock_storage = MagicMock()
    mock_blob = mock_storage.bucket.return_value.blob.return_value
    mock_blob.exists.return_value = False
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    res = tools.leggi_dieta()

    assert res["status"] == "error"
    assert tools.DIET_FILE_NAME in res["message"]
    assert tools.BUCKET_NAME in res["message"]
    mock_blob.download_as_text.assert_not_called()


def test_leggi_dieta_exception(monkeypatch):
    monkeypatch.setattr(
        tools,
        "_get_storage",
        MagicMock(side_effect=RuntimeError("GCS unavailable")),
    )

    res = tools.leggi_dieta()

    assert res == {"status": "error", "message": "GCS unavailable"}


def test_aggiorna_dieta_with_backup(monkeypatch):
    mock_storage = MagicMock()
    mock_bucket = mock_storage.bucket.return_value
    mock_blob = mock_bucket.blob.return_value
    mock_blob.exists.return_value = True
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)
    nuovo_menu = "# Nuovo Menu Settimanale\nColazione: Yogurt greco 200g, avena 40g e frutti di bosco."

    res = tools.aggiorna_dieta(nuovo_menu, "Sostituito pranzo")

    assert res["status"] == "success"
    assert "Sostituito pranzo" in res["message"]
    assert res["backup"] is not None
    assert re.match(rf"^backups/\d{{8}}_\d{{6}}_{re.escape(tools.DIET_FILE_NAME)}$", res["backup"])
    mock_bucket.copy_blob.assert_called_once_with(mock_blob, mock_bucket, res["backup"])
    mock_blob.upload_from_string.assert_called_once_with(
        nuovo_menu, content_type="text/markdown; charset=utf-8"
    )


def test_aggiorna_dieta_without_existing_blob(monkeypatch):
    mock_storage = MagicMock()
    mock_bucket = mock_storage.bucket.return_value
    mock_blob = mock_bucket.blob.return_value
    mock_blob.exists.return_value = False
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)
    primo_menu = "# Primo Menu Settimanale\nColazione: Yogurt greco 200g, avena 40g e mirtilli."

    res = tools.aggiorna_dieta(primo_menu, "Creazione iniziale")

    assert res["status"] == "success"
    assert res["backup"] is None
    mock_bucket.copy_blob.assert_not_called()
    mock_blob.upload_from_string.assert_called_once_with(
        primo_menu, content_type="text/markdown; charset=utf-8"
    )


@pytest.mark.parametrize("contenuto_invalido", ["", "   ", "# Corto"])
def test_aggiorna_dieta_rejects_empty_or_short_content(monkeypatch, contenuto_invalido):
    mock_get_storage = MagicMock()
    monkeypatch.setattr(tools, "_get_storage", mock_get_storage)

    res = tools.aggiorna_dieta(contenuto_invalido, "Modifica valida")

    assert res["status"] == "error"
    assert "troppo corto" in res["message"]
    mock_get_storage.assert_not_called()


@pytest.mark.parametrize("motivo_invalido", ["", "   "])
def test_aggiorna_dieta_rejects_empty_reason(monkeypatch, motivo_invalido):
    mock_get_storage = MagicMock()
    monkeypatch.setattr(tools, "_get_storage", mock_get_storage)
    menu_valido = "# Menu Completo\nColazione: Yogurt greco 200g, granola 40g e frutta fresca."

    res = tools.aggiorna_dieta(menu_valido, motivo_invalido)

    assert res["status"] == "error"
    assert "motivo_modifica" in res["message"]
    mock_get_storage.assert_not_called()


def test_aggiorna_dieta_exception(monkeypatch):
    monkeypatch.setattr(
        tools,
        "_get_storage",
        MagicMock(side_effect=RuntimeError("Permission denied")),
    )
    menu_valido = "# Menu Completo\nColazione: Yogurt greco 200g, granola 40g e frutta fresca."

    res = tools.aggiorna_dieta(menu_valido, "Test errore")

    assert res == {"status": "error", "message": "Permission denied"}


# ==============================================================================
# TOOLS PESATE (Firestore)
# ==============================================================================


def test_registra_pesata_explicit_date_and_rounding(monkeypatch):
    mock_db = MagicMock()
    mock_doc_ref = mock_db.collection.return_value.document.return_value
    mock_doc_ref.id = "pesata_123"
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.registra_pesata(peso_kg=95.846, data="2026-12-01", note="a digiuno")

    assert res == {
        "status": "success",
        "id": "pesata_123",
        "data": "2026-12-01",
        "peso_kg": 95.85,
        "note": "a digiuno",
    }
    mock_db.collection.assert_called_once_with("pesate")
    mock_doc_ref.set.assert_called_once()
    saved = mock_doc_ref.set.call_args[0][0]
    assert saved["data"] == "2026-12-01"
    assert saved["peso_kg"] == 95.85
    assert saved["note"] == "a digiuno"
    assert saved["created_at"] is firestore.SERVER_TIMESTAMP


def test_registra_pesata_default_today(monkeypatch):
    mock_db = MagicMock()
    mock_doc_ref = mock_db.collection.return_value.document.return_value
    mock_doc_ref.id = "pesata_today"
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.registra_pesata(peso_kg=80.0)

    assert res["status"] == "success"
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", res["data"])
    assert res["peso_kg"] == 80.0
    assert res["note"] == ""


@pytest.mark.parametrize("peso_invalido", [-5.0, 0.0, 30.0, 300.0, 500.0, float("nan"), float("inf")])
def test_registra_pesata_invalid_weight(monkeypatch, peso_invalido):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_pesata(peso_kg=peso_invalido)

    assert res["status"] == "error"
    assert "fuori intervallo plausibile" in res["message"]
    mock_get_db.assert_not_called()


@pytest.mark.parametrize("data_invalida", ["10/12/2026", "2026-02-30", "invalid"])
def test_registra_pesata_invalid_date(monkeypatch, data_invalida):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_pesata(peso_kg=85.0, data=data_invalida)

    assert res["status"] == "error"
    assert "Formato data" in res["message"]
    mock_get_db.assert_not_called()


def test_leggi_storico_pesate_multiple_docs(monkeypatch):
    mock_db = MagicMock()
    mock_query = mock_db.collection.return_value.order_by.return_value.limit.return_value
    mock_query.stream.return_value = [
        _make_doc("p2", {"data": "2026-12-10", "peso_kg": 95.5, "note": "", "created_at": "ts2"}),
        _make_doc("p1", {"data": "2026-12-08", "peso_kg": 96.0, "note": "mattina", "created_at": "ts1"}),
    ]
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.leggi_storico_pesate(limite=5)

    assert res["status"] == "success"
    assert res["count"] == 2
    assert res["pesate"] == [
        {"id": "p2", "data": "2026-12-10", "peso_kg": 95.5, "note": ""},
        {"id": "p1", "data": "2026-12-08", "peso_kg": 96.0, "note": "mattina"},
    ]
    mock_db.collection.assert_called_once_with("pesate")
    mock_db.collection.return_value.order_by.assert_called_once_with(
        "data", direction=firestore.Query.DESCENDING
    )
    mock_db.collection.return_value.order_by.return_value.limit.assert_called_once_with(5)


def test_leggi_storico_pesate_empty(monkeypatch):
    mock_db = MagicMock()
    mock_db.collection.return_value.order_by.return_value.limit.return_value.stream.return_value = []
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.leggi_storico_pesate()

    assert res == {"status": "success", "count": 0, "pesate": []}


@pytest.mark.parametrize("limite_invalido", [0, -5, 101])
def test_leggi_storico_pesate_invalid_limit(monkeypatch, limite_invalido):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.leggi_storico_pesate(limite=limite_invalido)

    assert res["status"] == "error"
    assert "Limite" in res["message"]
    mock_get_db.assert_not_called()


# ==============================================================================
# TOOLS ALLENAMENTI (Firestore)
# ==============================================================================


def test_registra_allenamento_full_params(monkeypatch):
    mock_db = MagicMock()
    mock_doc_ref = mock_db.collection.return_value.document.return_value
    mock_doc_ref.id = "all_123"
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.registra_allenamento(
        tipo="  Bici Indoor  ",
        durata_min=45,
        calorie_stimate=420,
        data="2026-12-09",
        note="180W medi",
    )

    assert res == {
        "status": "success",
        "id": "all_123",
        "allenamento": {
            "data": "2026-12-09",
            "tipo": "bici indoor",
            "durata_min": 45,
            "calorie_stimate": 420,
            "note": "180W medi",
        },
    }
    mock_db.collection.assert_called_once_with("allenamenti")
    saved = mock_doc_ref.set.call_args[0][0]
    assert saved["created_at"] is firestore.SERVER_TIMESTAMP


def test_registra_allenamento_optional_defaults(monkeypatch):
    mock_db = MagicMock()
    mock_doc_ref = mock_db.collection.return_value.document.return_value
    mock_doc_ref.id = "all_today"
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.registra_allenamento(tipo="Pesi", durata_min=60)

    assert res["status"] == "success"
    assert res["allenamento"]["tipo"] == "pesi"
    assert res["allenamento"]["calorie_stimate"] is None
    assert res["allenamento"]["note"] == ""
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", res["allenamento"]["data"])


@pytest.mark.parametrize("durata_invalida", [-10, 0, 1441])
def test_registra_allenamento_invalid_duration(monkeypatch, durata_invalida):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_allenamento(tipo="corsa", durata_min=durata_invalida)

    assert res["status"] == "error"
    assert "non valida" in res["message"]
    mock_get_db.assert_not_called()


@pytest.mark.parametrize("tipo_invalido", ["", "   "])
def test_registra_allenamento_empty_tipo(monkeypatch, tipo_invalido):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_allenamento(tipo=tipo_invalido, durata_min=30)

    assert res["status"] == "error"
    assert "tipologia" in res["message"]
    mock_get_db.assert_not_called()


@pytest.mark.parametrize("calorie_invalide", [-100, 0, 10001])
def test_registra_allenamento_invalid_calories(monkeypatch, calorie_invalide):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_allenamento(tipo="corsa", durata_min=30, calorie_stimate=calorie_invalide)

    assert res["status"] == "error"
    assert "fuori intervallo plausibile" in res["message"]
    mock_get_db.assert_not_called()


@pytest.mark.parametrize("data_invalida", ["2026-13-01", "10-12-2026"])
def test_registra_allenamento_invalid_date(monkeypatch, data_invalida):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_allenamento(tipo="corsa", durata_min=30, data=data_invalida)

    assert res["status"] == "error"
    assert "Formato data" in res["message"]
    mock_get_db.assert_not_called()


def test_leggi_storico_allenamenti_without_filter(monkeypatch):
    mock_db = MagicMock()
    mock_coll = mock_db.collection.return_value
    mock_coll.order_by.return_value.limit.return_value.stream.return_value = [
        _make_doc(
            "a1",
            {
                "data": "2026-12-10",
                "tipo": "pesi",
                "durata_min": 50,
                "calorie_stimate": 300,
                "note": "",
                "created_at": "ts",
            },
        )
    ]
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.leggi_storico_allenamenti(limite=10)

    assert res["status"] == "success"
    assert res["count"] == 1
    assert res["allenamenti"] == [
        {
            "id": "a1",
            "data": "2026-12-10",
            "tipo": "pesi",
            "durata_min": 50,
            "calorie_stimate": 300,
            "note": "",
        }
    ]
    mock_coll.where.assert_not_called()
    mock_coll.order_by.assert_called_once_with("data", direction=firestore.Query.DESCENDING)
    mock_coll.order_by.return_value.limit.assert_called_once_with(10)


def test_leggi_storico_allenamenti_with_tipo_filter(monkeypatch):
    mock_db = MagicMock()
    mock_coll = mock_db.collection.return_value
    mock_filtered = mock_coll.where.return_value
    mock_filtered.order_by.return_value.limit.return_value.stream.return_value = []
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.leggi_storico_allenamenti(limite=7, tipo="  Bici Indoor  ")

    assert res == {"status": "success", "count": 0, "allenamenti": []}
    mock_coll.where.assert_called_once_with("tipo", "==", "bici indoor")
    mock_filtered.order_by.assert_called_once_with("data", direction=firestore.Query.DESCENDING)
    mock_filtered.order_by.return_value.limit.assert_called_once_with(7)


@pytest.mark.parametrize("limite_invalido", [0, -5, 101])
def test_leggi_storico_allenamenti_invalid_limit(monkeypatch, limite_invalido):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.leggi_storico_allenamenti(limite=limite_invalido)

    assert res["status"] == "error"
    assert "Limite" in res["message"]
    mock_get_db.assert_not_called()


# ==============================================================================
# TOOLS SPESA (leggi_menu_periodo)
# ==============================================================================

_SAMPLE_DIET_MD = """# Piano Alimentare
| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |
| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |
| **30/12** | Mer | **Rulli** | 2.250 | 172 | Yogurt greco 200g | Fiocchi di latte 150g | Pasta integrale 90g + tonno | Tacchino 200g |
| **31/12** | Gio | **San Silvestro** | ~2.450 | 155 | Yogurt greco 200g | 1 mela | Merluzzo 180g | Cenone |
| **01/01** | Ven | **Capodanno** | ~2.150 | 155 | Yogurt greco 200g | 1 kiwi | Carne magra | Vellutata + pollo 180g |

## 3. Regole Pratiche e Gestione
* **Senza Lattosio:** Tutti i latticini sono delattosati.
"""


def test_leggi_menu_periodo_year_boundary_and_rules(monkeypatch):
    monkeypatch.setattr(
        tools,
        "leggi_dieta",
        lambda: {"status": "success", "file": "dieta.md", "contenuto": _SAMPLE_DIET_MD},
    )

    res = tools.leggi_menu_periodo(giorni=4, data_inizio="2026-12-30")

    assert res["status"] == "success"
    assert res["data_inizio"] == "2026-12-30"
    assert res["data_fine"] == "2027-01-02"
    assert res["giorni_richiesti"] == 4
    assert res["giorni_trovati"] == 3
    assert [d["data_iso"] for d in res["menu_giorni"]] == [
        "2026-12-30",
        "2026-12-31",
        "2027-01-01",
    ]
    assert res["date_non_trovate"] == ["2027-01-02"]
    assert "Senza Lattosio" in res["regole_pratiche"]


def test_leggi_menu_periodo_exclude_today(monkeypatch):
    monkeypatch.setattr(
        tools,
        "leggi_dieta",
        lambda: {"status": "success", "file": "dieta.md", "contenuto": _SAMPLE_DIET_MD},
    )

    res = tools.leggi_menu_periodo(giorni=2, includi_oggi=False)

    assert res["status"] == "success"
    assert res["giorni_richiesti"] == 2
    assert res["data_inizio"] != res["data_fine"]


@pytest.mark.parametrize("giorni_invalidi", [0, -3, 32, True])
def test_leggi_menu_periodo_invalid_days(monkeypatch, giorni_invalidi):
    mock_leggi = MagicMock()
    monkeypatch.setattr(tools, "leggi_dieta", mock_leggi)

    res = tools.leggi_menu_periodo(giorni=giorni_invalidi)

    assert res["status"] == "error"
    assert "Numero di giorni" in res["message"]
    mock_leggi.assert_not_called()


def test_leggi_menu_periodo_invalid_date_and_gcs_error(monkeypatch):
    mock_leggi = MagicMock()
    monkeypatch.setattr(tools, "leggi_dieta", mock_leggi)

    bad_date = tools.leggi_menu_periodo(giorni=3, data_inizio="30/12/2026")
    assert bad_date["status"] == "error"
    assert "Formato data" in bad_date["message"]
    mock_leggi.assert_not_called()

    monkeypatch.setattr(
        tools,
        "leggi_dieta",
        lambda: {"status": "error", "message": "Bucket non trovato"},
    )
    err = tools.leggi_menu_periodo(giorni=3, data_inizio="2026-12-30")
    assert err == {"status": "error", "message": "Bucket non trovato"}


# ==============================================================================
# TOOLS IDRATAZIONE (Firestore)
# ==============================================================================


def test_registra_liquidi_valid_acqua_and_tisana(monkeypatch):
    mock_db = MagicMock()
    mock_doc_ref = mock_db.collection.return_value.document.return_value
    mock_doc_ref.id = "hyd_123"
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.registra_liquidi(
        quantita_ml=250,
        tipo="  Tisana  ",
        data="2026-12-11",
        note="arancia e cannella",
    )

    assert res == {
        "status": "success",
        "id": "hyd_123",
        "registrazione": {
            "data": "2026-12-11",
            "tipo": "tisana",
            "quantita_ml": 250,
            "note": "arancia e cannella",
        },
    }
    mock_db.collection.assert_called_once_with("idratazione")
    saved = mock_doc_ref.set.call_args[0][0]
    assert saved["created_at"] is firestore.SERVER_TIMESTAMP


def test_registra_liquidi_defaults(monkeypatch):
    mock_db = MagicMock()
    mock_doc_ref = mock_db.collection.return_value.document.return_value
    mock_doc_ref.id = "hyd_def"
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.registra_liquidi(quantita_ml=500)

    assert res["status"] == "success"
    assert res["registrazione"]["tipo"] == "acqua"
    assert res["registrazione"]["quantita_ml"] == 500
    assert re.match(r"^\d{4}-\d{2}-\d{2}$", res["registrazione"]["data"])


@pytest.mark.parametrize("ml_invalido", [-50, 0, 9, 5001, True])
def test_registra_liquidi_invalid_ml(monkeypatch, ml_invalido):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.registra_liquidi(quantita_ml=ml_invalido)

    assert res["status"] == "error"
    assert "Quantità liquidi" in res["message"]
    mock_get_db.assert_not_called()


def test_registra_liquidi_empty_tipo_and_bad_date(monkeypatch):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    bad_tipo = tools.registra_liquidi(quantita_ml=250, tipo="   ")
    assert bad_tipo["status"] == "error"
    assert "tipologia" in bad_tipo["message"]

    bad_date = tools.registra_liquidi(quantita_ml=250, data="11/12/2026")
    assert bad_date["status"] == "error"
    assert "Formato data" in bad_date["message"]
    mock_get_db.assert_not_called()


def test_leggi_idratazione_giorno_aggregates_and_empty(monkeypatch):
    mock_db = MagicMock()
    mock_where = mock_db.collection.return_value.where.return_value
    mock_where.stream.return_value = [
        _make_doc("h1", {"data": "2026-12-11", "tipo": "acqua", "quantita_ml": 500, "note": "", "created_at": "t1"}),
        _make_doc("h2", {"data": "2026-12-11", "tipo": "tisana", "quantita_ml": 250, "note": "zenzero", "created_at": "t2"}),
        _make_doc("h3", {"data": "2026-12-11", "tipo": "acqua", "quantita_ml": 750, "note": "borraccia", "created_at": "t3"}),
    ]
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res = tools.leggi_idratazione_giorno(data="2026-12-11")

    assert res["status"] == "success"
    assert res["data"] == "2026-12-11"
    assert res["totale_ml"] == 1500
    assert res["totale_litri"] == 1.5
    assert res["per_tipo"] == {"acqua": 1250, "tisana": 250}
    assert res["count"] == 3
    assert all("created_at" not in item for item in res["registrazioni"])
    mock_db.collection.assert_called_once_with("idratazione")
    mock_db.collection.return_value.where.assert_called_once_with("data", "==", "2026-12-11")

    mock_where.stream.return_value = []
    empty_res = tools.leggi_idratazione_giorno(data="2026-12-12")
    assert empty_res == {
        "status": "success",
        "data": "2026-12-12",
        "totale_ml": 0,
        "totale_litri": 0.0,
        "per_tipo": {},
        "count": 0,
        "registrazioni": [],
    }


def test_leggi_idratazione_giorno_invalid_date(monkeypatch):
    mock_get_db = MagicMock()
    monkeypatch.setattr(tools, "_get_db", mock_get_db)

    res = tools.leggi_idratazione_giorno(data="11-12-2026")

    assert res["status"] == "error"
    assert "Formato data" in res["message"]
    mock_get_db.assert_not_called()


def test_resolve_project_id_handles_numeric_project_number(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "999999999999")
    monkeypatch.setenv("FIRESTORE_PROJECT_ID", "explicit-proj")
    assert tools._resolve_project_id() == "explicit-proj"

    monkeypatch.delenv("FIRESTORE_PROJECT_ID", raising=False)
    assert tools._resolve_project_id() == "mycalburn"

    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "custom-proj")
    assert tools._resolve_project_id() == "custom-proj"


def test_aggiorna_pasto_giorno_updates_single_cell_with_backup(monkeypatch):
    sample_md = (
        "# Piano\n"
        "| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |\n"
        "| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |\n"
        "| **11/12** | Ven | **Riposo** | 2.300 | 155 | Yogurt greco | Pera | Bresaola | Pizza |\n"
        "| **12/12** | Sab | **Rulli** | 2.650 | 160 | Porridge | Banana | Riso e pollo | Salmone |\n"
    )
    mock_storage = MagicMock()
    mock_bucket = mock_storage.bucket.return_value
    mock_blob = mock_bucket.blob.return_value
    mock_blob.exists.return_value = True
    mock_blob.download_as_text.return_value = sample_md
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    res = tools.aggiorna_pasto_giorno(
        data="2026-12-12",
        pasto="pranzo",
        nuovo_testo="Pasta integrale (100 g) e tonno al naturale (160 g)",
        motivo_modifica="Sostituito pranzo sabato",
    )

    assert res["status"] == "success"
    assert res["data"] == "2026-12-12"
    assert res["data_dd_mm"] == "12/12"
    assert res["pasto"] == "pranzo"
    assert res["vecchio_testo"] == "Riso e pollo"
    assert res["nuovo_testo"] == "Pasta integrale (100 g) e tonno al naturale (160 g)"
    assert res["backup"].endswith("_dieta.md")

    mock_bucket.copy_blob.assert_called_once()
    written_md = mock_blob.upload_from_string.call_args.args[0]
    assert "| **11/12** | Ven | **Riposo** | 2.300 | 155 | Yogurt greco | Pera | Bresaola | Pizza |" in written_md
    assert "| **12/12** | Sab | **Rulli** | 2.650 | 160 | Porridge | Banana | Pasta integrale (100 g) e tonno al naturale (160 g) | Salmone |" in written_md

    # Normalizza 'spuntino' -> 'spuntini'
    res_sp = tools.aggiorna_pasto_giorno(
        data="2026-12-11",
        pasto="Spuntino",
        nuovo_testo="Mela e mandorle (20 g)",
        motivo_modifica="Cambio spuntino",
    )
    assert res_sp["status"] == "success"
    assert res_sp["pasto"] == "spuntini"


def test_aggiorna_pasto_giorno_validation_and_missing_day(monkeypatch):
    mock_get_storage = MagicMock()
    monkeypatch.setattr(tools, "_get_storage", mock_get_storage)

    assert "Formato data" in tools.aggiorna_pasto_giorno("12/12/2026", "pranzo", "Pasta e tonno", "motivo")["message"]
    assert "Pasto" in tools.aggiorna_pasto_giorno("2026-12-12", "merenda", "Pasta e tonno", "motivo")["message"]
    assert "minimo 3" in tools.aggiorna_pasto_giorno("2026-12-12", "pranzo", "ok", "motivo")["message"]
    assert "'|'" in tools.aggiorna_pasto_giorno("2026-12-12", "pranzo", "Pollo | riso", "motivo")["message"]
    assert "motivo_modifica" in tools.aggiorna_pasto_giorno("2026-12-12", "pranzo", "Pollo e riso", "   ")["message"]
    mock_get_storage.assert_not_called()

    sample_md = "| **11/12** | Ven | Riposo | 2.300 | 155 | Yogurt | Pera | Bresaola | Pizza |"
    mock_storage = MagicMock()
    mock_blob = mock_storage.bucket.return_value.blob.return_value
    mock_blob.exists.return_value = True
    mock_blob.download_as_text.return_value = sample_md
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    missing = tools.aggiorna_pasto_giorno("2026-12-31", "cena", "Pesce spada", "Cambio cena")
    assert missing["status"] == "error"
    assert "non trovato" in missing["message"]
    mock_blob.upload_from_string.assert_not_called()


def test_registra_e_rimuovi_e_leggi_pasti_giorno(monkeypatch):
    pasti_store: dict[str, dict] = {}

    class FakeSnap:
        def __init__(self, doc_id: str):
            self._id = doc_id

        @property
        def exists(self) -> bool:
            return self._id in pasti_store

        def to_dict(self):
            return dict(pasti_store[self._id])

    class FakeDocRef:
        def __init__(self, doc_id: str):
            self._id = doc_id

        def get(self):
            return FakeSnap(self._id)

        def set(self, data, merge=False):
            pasti_store[self._id] = dict(data)

        def delete(self):
            pasti_store.pop(self._id, None)

    class FakeQuery:
        def __init__(self, data_filter: str):
            self._data_filter = data_filter

        def stream(self):
            return [
                _make_doc(k, v)
                for k, v in pasti_store.items()
                if v.get("data") == self._data_filter
            ]

    class FakeCollection:
        def document(self, doc_id: str):
            return FakeDocRef(doc_id)

        def where(self, _field: str, _op: str, value: str):
            return FakeQuery(value)

    mock_db = MagicMock()
    mock_db.collection.return_value = FakeCollection()
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    # Registrazione fatto con alias 'spuntino' -> 'spuntini'
    res_sp = tools.registra_pasto(
        pasto="Spuntino",
        stato="fatto",
        data="2026-12-12",
        previsto="150 g fiocchi di latte",
    )
    assert res_sp["status"] == "success"
    assert res_sp["id"] == "2026-12-12_spuntini"
    assert res_sp["registrazione"]["consumato"] == "150 g fiocchi di latte"

    # Registrazione sostituito
    res_pr = tools.registra_pasto(
        pasto="pranzo",
        stato="sostituito",
        consumato="Pizza margherita al ristorante",
        data="2026-12-12",
        note="Ribilanciata cena",
    )
    assert res_pr["status"] == "success"
    assert res_pr["id"] == "2026-12-12_pranzo"

    # Errori di validazione
    assert tools.registra_pasto(pasto="merenda", stato="fatto")["status"] == "error"
    assert tools.registra_pasto(pasto="cena", stato="mangiato")["status"] == "error"
    assert tools.registra_pasto(pasto="pranzo", stato="sostituito", consumato="ok")["status"] == "error"

    # Lettura giorno aggregata
    giorno = tools.leggi_pasti_giorno(data="2026-12-12")
    assert giorno["status"] == "success"
    assert giorno["completati"] == 2
    assert giorno["fatti"] == 1
    assert giorno["sostituiti"] == 1
    assert "spuntini" in giorno["per_pasto"]
    assert "pranzo" in giorno["per_pasto"]

    # Rimozione pasto
    del_res = tools.rimuovi_pasto(pasto="spuntino", data="2026-12-12")
    assert del_res == {"status": "success", "id": "2026-12-12_spuntini", "deleted": True}
    assert tools.leggi_pasti_giorno(data="2026-12-12")["completati"] == 1


def test_aggiorna_target_giorno_updates_activity_and_kcal_preserving_meals(monkeypatch):
    sample_md = (
        "# Piano\n"
        "| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |\n"
        "| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |\n"
        "| **12/12** | Sab | **Hiking** | 2.850 | 160 | Yogurt | Pera | Pollo e riso | Salmone |\n"
    )
    mock_storage = MagicMock()
    mock_bucket = mock_storage.bucket.return_value
    mock_blob = mock_bucket.blob.return_value
    mock_blob.exists.return_value = True
    mock_blob.download_as_text.return_value = sample_md
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    res = tools.aggiorna_target_giorno(
        data="2026-12-12",
        attivita="**Pesi (45 min)**",
        kcal="2.550",
        proteine="165",
        motivo_modifica="Pesi al posto di hiking",
    )
    assert res["status"] == "success"
    assert res["vecchio_target"] == {"attivita": "**Hiking**", "kcal": "2.850", "proteine": "160"}
    assert res["nuovo_target"] == {"attivita": "**Pesi (45 min)**", "kcal": "2.550", "proteine": "165"}
    written_md = mock_blob.upload_from_string.call_args.args[0]
    assert "| **12/12** | Sab | **Pesi (45 min)** | 2.550 | 165 | Yogurt | Pera | Pollo e riso | Salmone |" in written_md

    # Errori di validazione & data mancante
    assert tools.aggiorna_target_giorno("12/12/2026", "Pesi", "2500", "160", "motivo")["status"] == "error"
    assert tools.aggiorna_target_giorno("2026-12-12", "", "2500", "160", "motivo")["status"] == "error"
    assert tools.aggiorna_target_giorno("2026-12-12", "Pesi | gym", "2500", "160", "motivo")["status"] == "error"
    assert tools.aggiorna_target_giorno("2026-12-31", "Pesi", "2500", "160", "motivo")["status"] == "error"


def test_calcola_copertura_dieta_year_rollover_and_empty():
    sample_md = (
        "# Piano\n"
        "| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |\n"
        "| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |\n"
        "| **08/12** | Mar | Riposo | 2.300 | 155 | Yogurt | Frutta | Riso e pollo | Pesce |\n"
        "| **31/12** | Gio | Rulli | 2.600 | 160 | Yogurt | Frutta | Pasta e tonno | Tacchino |\n"
        "| **01/01** | Ven | Riposo | 2.300 | 155 | Yogurt | Frutta | Orzo | Uova |\n"
        "| **10/01** | Dom | **Hiking** | 2.850 | 160 | Pancake | Pera | Pollo | Pizza |\n"
    )
    cov_ok = tools.calcola_copertura_dieta(sample_md, oggi="2026-12-12")
    assert cov_ok == {
        "totale_giorni": 4,
        "prima_data": "2026-12-08",
        "ultima_data": "2027-01-10",
        "giorni_rimanenti": 29,
        "in_scadenza": False,
        "scaduto": False,
        "prossima_data_consigliata": "2027-01-11",
    }

    cov_expiring = tools.calcola_copertura_dieta(sample_md, oggi="2027-01-06")
    assert cov_expiring["giorni_rimanenti"] == 4
    assert cov_expiring["in_scadenza"] is True
    assert cov_expiring["scaduto"] is False

    cov_expired = tools.calcola_copertura_dieta(sample_md, oggi="2027-01-12")
    assert cov_expired["giorni_rimanenti"] == -2
    assert cov_expired["in_scadenza"] is True
    assert cov_expired["scaduto"] is True
    assert cov_expired["prossima_data_consigliata"] == "2027-01-12"

    cov_empty = tools.calcola_copertura_dieta("# Solo titolo", oggi="2026-12-12")
    assert cov_empty["totale_giorni"] == 0
    assert cov_empty["in_scadenza"] is True
    assert cov_empty["scaduto"] is True


def test_aggiungi_giorni_menu_appends_before_section3_and_validates(monkeypatch):
    sample_md = (
        "# Piano\n\n"
        "### Settimana 5 (dal 04/01 al 10/01)\n\n"
        "| Data | Giorno | Tipo Giornata & Attività | Kcal | Prot (g) | Colazione | Spuntini | Pranzo | Cena |\n"
        "| :--- | :--- | :--- | :---: | :---: | :--- | :--- | :--- | :--- |\n"
        "| **10/01** | Dom | Riposo + Pasto Libero | 2.300 | 155 | Yogurt | Pera | Pollo | Pizza |\n\n"
        "---\n\n"
        "## 3. Regole Pratiche e Gestione\n"
        "- Latticini sempre senza lattosio.\n"
    )
    mock_storage = MagicMock()
    mock_blob = mock_storage.bucket.return_value.blob.return_value
    mock_blob.exists.return_value = True
    mock_blob.download_as_text.return_value = sample_md
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    nuovi = [
        {
            "data": "2027-01-12",
            "attivita": "**Bici indoor 50'**",
            "kcal": 2600,
            "proteine": "160",
            "colazione": "Porridge con latte senza lattosio",
            "spuntini": "250 g yogurt greco 0% senza lattosio",
            "pranzo": "100 g farro, 180 g tacchino, zucchine",
            "cena": "250 g orata al forno, patate 200 g",
        },
        {
            "data": "2027-01-11",
            "attivita": "Riposo",
            "kcal": "2.300",
            "proteine": 155,
            "colazione": "Yogurt greco 0% senza lattosio, 3 fette",
            "spuntini": "20 g mandorle + 1 mela",
            "pranzo": "90 g riso basmati, 160 g pollo, broccoli",
            "cena": "200 g merluzzo, insalata mista",
        },
    ]

    res = tools.aggiungi_giorni_menu(nuovi, "Estensione settimana 6")
    assert res["status"] == "success"
    assert res["giorni_aggiunti"] == 2
    assert res["date_aggiunte"] == ["2027-01-11", "2027-01-12"]
    assert res["titolo_sezione"] == "Settimana 6 (dal 11/01 al 12/01)"

    written_md = mock_blob.upload_from_string.call_args.args[0]
    assert "### Settimana 6 (dal 11/01 al 12/01)" in written_md
    assert "| **11/01** | Lun | Riposo | 2.300 | 155 |" in written_md
    assert "| **12/01** | Mar | **Bici indoor 50'** | 2600 | 160 |" in written_md
    assert written_md.index("### Settimana 6") < written_md.index("## 3. Regole Pratiche e Gestione")

    # Rifiuta data già presente e input non validi
    dup = tools.aggiungi_giorni_menu([dict(nuovi[1], data="2027-01-10")], "Duplicato")
    assert dup["status"] == "error"
    assert "già presente" in dup["message"]

    assert tools.aggiungi_giorni_menu([], "Vuoto")["status"] == "error"
    assert tools.aggiungi_giorni_menu([nuovi[0]] * 15, "Troppi")["status"] == "error"
    bad_pipe = dict(nuovi[0], cena="Salmone | limone")
    assert tools.aggiungi_giorni_menu([bad_pipe], "Pipe")["status"] == "error"


def test_registra_allenamento_blocks_duplicate_and_allows_distinct_or_forced(monkeypatch):
    stored_docs: list[tuple[str, dict]] = [
        (
            "strava_21316226075",
            {
                "data": "2026-12-12",
                "tipo": "pesi",
                "durata_min": 34,
                "calorie_stimate": 292,
                "source": "strava",
            },
        ),
        (
            "strava_21097599870",
            {
                "data": "2026-11-23",
                "tipo": "bici indoor",
                "durata_min": 45,
                "calorie_stimate": 386,
                "source": "strava",
            },
        ),
    ]

    class FakeQuery:
        def __init__(self, target_date: str):
            self._target_date = target_date

        def stream(self):
            return [_make_doc(doc_id, data) for doc_id, data in stored_docs if data["data"] == self._target_date]

    created_refs: list[tuple[str, dict]] = []

    class FakeDocRef:
        def __init__(self, doc_id: str):
            self.id = doc_id

        def set(self, payload: dict):
            created_refs.append((self.id, payload))

    class FakeCollection:
        def where(self, _field: str, _op: str, value: str):
            return FakeQuery(value)

        def document(self):
            return FakeDocRef(f"manual_{len(created_refs) + 1}")

    mock_db = MagicMock()
    mock_db.collection.return_value = FakeCollection()
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    # Blocca duplicato esatto
    dup_exact = tools.registra_allenamento(tipo="Pesi", durata_min=34, calorie_stimate=292, data="2026-12-12")
    assert dup_exact["status"] == "error"
    assert dup_exact["duplicate"] is True
    assert dup_exact["existing_id"] == "strava_21316226075"
    assert len(created_refs) == 0

    # Blocca duplicato dentro tolleranza (±5 min, ±60 kcal) anche senza calorie
    dup_tol = tools.registra_allenamento(tipo="pesi", durata_min=37, data="2026-12-12")
    assert dup_tol["status"] == "error"
    assert dup_tol["duplicate"] is True
    assert len(created_refs) == 0

    # Consente seconda sessione legittima nello stesso giorno con durata diversa (Cool Down 3 min vs 45 min)
    distinct = tools.registra_allenamento(tipo="bici indoor", durata_min=3, calorie_stimate=11, data="2026-11-23")
    assert distinct["status"] == "success"
    assert distinct["id"] == "manual_1"

    # Consente forza_duplicato=True
    forced = tools.registra_allenamento(
        tipo="pesi", durata_min=34, calorie_stimate=292, data="2026-12-12", forza_duplicato=True
    )
    assert forced["status"] == "success"
    assert forced["id"] == "manual_2"

    # Rifiuta forza_duplicato non booleano
    bad_flag = tools.registra_allenamento(tipo="pesi", durata_min=34, data="2026-12-12", forza_duplicato="si")
    assert bad_flag["status"] == "error"


def test_elimina_allenamento_success_not_found_and_validation(monkeypatch):
    docs_store = {"all_123": {"data": "2026-12-12", "tipo": "pesi"}}

    class FakeSnap:
        def __init__(self, doc_id: str):
            self._id = doc_id

        @property
        def exists(self) -> bool:
            return self._id in docs_store

    class FakeDocRef:
        def __init__(self, doc_id: str):
            self._id = doc_id

        def get(self):
            return FakeSnap(self._id)

        def delete(self):
            docs_store.pop(self._id, None)

    mock_db = MagicMock()
    mock_db.collection.return_value.document.side_effect = FakeDocRef
    monkeypatch.setattr(tools, "_get_db", lambda: mock_db)

    res_ok = tools.elimina_allenamento("all_123")
    assert res_ok == {"status": "success", "id": "all_123", "deleted": True}
    assert "all_123" not in docs_store

    res_missing = tools.elimina_allenamento("all_123")
    assert res_missing["status"] == "error"
    assert res_missing["not_found"] is True

    assert tools.elimina_allenamento("")["status"] == "error"
    assert tools.elimina_allenamento("bad/id")["status"] == "error"


def test_leggi_dieta_ttl_cache_and_invalidation(monkeypatch):
    mock_storage = MagicMock()
    mock_blob = mock_storage.bucket.return_value.blob.return_value
    mock_blob.exists.return_value = True
    mock_blob.download_as_text.return_value = "# Dieta v1\nColazione: Yogurt senza lattosio"
    monkeypatch.setattr(tools, "_get_storage", lambda: mock_storage)

    # Prima lettura da GCS -> popola la cache
    res1 = tools.leggi_dieta()
    assert res1["status"] == "success"
    assert res1["cached"] is False
    assert mock_blob.download_as_text.call_count == 1

    # Seconda lettura entro TTL -> hit da cache, 0 chiamate aggiuntive a GCS
    res2 = tools.leggi_dieta()
    assert res2["status"] == "success"
    assert res2["cached"] is True
    assert mock_blob.download_as_text.call_count == 1

    # Bypass esplicito per scritture
    res3 = tools.leggi_dieta(usa_cache=False)
    assert res3["cached"] is False
    assert mock_blob.download_as_text.call_count == 2

    # aggiorna_dieta aggiorna subito la cache in memoria
    nuovo_md = "# Dieta v2\n" + ("Riga menu completa di esempio per superare DIETA_MIN_LENGTH.\n" * 2)
    upd = tools.aggiorna_dieta(nuovo_md, "Aggiornamento test cache")
    assert upd["status"] == "success"
    res4 = tools.leggi_dieta()
    assert res4["cached"] is True
    assert "Dieta v2" in res4["contenuto"]
    assert mock_blob.download_as_text.call_count == 2

    # Invalidazione esplicita forza rilettura
    tools.invalida_cache_dieta()
    mock_blob.download_as_text.return_value = "# Dieta v3\n"
    res5 = tools.leggi_dieta()
    assert res5["cached"] is False
    assert "Dieta v3" in res5["contenuto"]
    assert mock_blob.download_as_text.call_count == 3
