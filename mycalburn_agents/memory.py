import os
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from google.adk.memory._sqlite_memory_service import SqliteMemoryService
from google.adk.memory.vertex_ai_memory_bank_service import VertexAiMemoryBankService
from google.adk.runners import Runner
from google.adk.sessions import VertexAiSessionService
from google.adk.sessions.sqlite_session_service import SqliteSessionService

from .agent import root_agent

load_dotenv()

DEFAULT_ADK_DIR = Path(__file__).resolve().parent / ".adk"
DEFAULT_SESSION_DB_PATH = DEFAULT_ADK_DIR / "session.db"
DEFAULT_MEMORY_DB_PATH = DEFAULT_ADK_DIR / "memory.db"


def _resolve_db_path(db_path: Optional[Path], env_var: str, default_path: Path) -> Path:
    if db_path is not None:
        return Path(db_path)
    env_val = os.getenv(env_var)
    if env_val:
        return Path(env_val)
    return default_path


def _resolve_vertex_config(
    project: Optional[str],
    location: Optional[str],
    agent_engine_id: Optional[str],
) -> tuple[str, str, str]:
    resolved_project = project or os.getenv("GOOGLE_CLOUD_PROJECT", "mycalburn")
    resolved_location = (
        location
        or os.getenv("AGENT_ENGINE_LOCATION")
        or os.getenv("GOOGLE_CLOUD_LOCATION", "europe-west8")
    )
    resolved_engine_id = (agent_engine_id or os.getenv("AGENT_ENGINE_ID") or "").strip()
    if not resolved_engine_id:
        raise ValueError(
            "AGENT_ENGINE_ID non configurato. Passa `agent_engine_id` oppure impostalo in .env."
        )
    return resolved_project, resolved_location, resolved_engine_id


def build_sqlite_uri(path: Path) -> str:
    """Restituisce l'URI sqlite:/// compatibile con ADK CLI (`adk web` / `adk api_server`)."""
    return f"sqlite:///{Path(path).resolve()}"


def build_agent_engine_uri(project: str, location: str, agent_engine_id: str) -> str:
    """Restituisce l'URI agentengine:// completo per ADK CLI."""
    return f"agentengine://projects/{project}/locations/{location}/reasoningEngines/{agent_engine_id}"


def create_session_service(db_path: Optional[Path] = None) -> SqliteSessionService:
    """Crea un SqliteSessionService persistente per le sessioni locali."""
    resolved = _resolve_db_path(db_path, "MYCALBURN_SESSION_DB", DEFAULT_SESSION_DB_PATH)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSessionService(db_path=str(resolved))


def create_memory_service(db_path: Optional[Path] = None) -> SqliteMemoryService:
    """Crea un SqliteMemoryService persistente per il richiamo cross-sessione."""
    resolved = _resolve_db_path(db_path, "MYCALBURN_MEMORY_DB", DEFAULT_MEMORY_DB_PATH)
    resolved.parent.mkdir(parents=True, exist_ok=True)
    return SqliteMemoryService(db_path=str(resolved))


def create_vertex_session_service(
    project: Optional[str] = None,
    location: Optional[str] = None,
    agent_engine_id: Optional[str] = None,
) -> VertexAiSessionService:
    """Crea un VertexAiSessionService collegato a Vertex AI Agent Engine."""
    resolved_project, resolved_location, resolved_engine_id = _resolve_vertex_config(
        project, location, agent_engine_id
    )
    return VertexAiSessionService(
        project=resolved_project,
        location=resolved_location,
        agent_engine_id=resolved_engine_id,
    )


def create_vertex_memory_service(
    project: Optional[str] = None,
    location: Optional[str] = None,
    agent_engine_id: Optional[str] = None,
) -> VertexAiMemoryBankService:
    """Crea un VertexAiMemoryBankService collegato a Vertex AI Agent Engine Memory Bank."""
    resolved_project, resolved_location, resolved_engine_id = _resolve_vertex_config(
        project, location, agent_engine_id
    )
    return VertexAiMemoryBankService(
        project=resolved_project,
        location=resolved_location,
        agent_engine_id=resolved_engine_id,
    )


def create_runner(
    app_name: str = "mycalburn_agents",
    backend: str = "sqlite",
    session_db_path: Optional[Path] = None,
    memory_db_path: Optional[Path] = None,
    project: Optional[str] = None,
    location: Optional[str] = None,
    agent_engine_id: Optional[str] = None,
) -> Runner:
    """Crea un Runner ADK configurato con sessioni e memoria persistenti (`sqlite` o `vertex`)."""
    if backend == "sqlite":
        session_service = create_session_service(session_db_path)
        memory_service = create_memory_service(memory_db_path)
    elif backend == "vertex":
        session_service = create_vertex_session_service(project, location, agent_engine_id)
        memory_service = create_vertex_memory_service(project, location, agent_engine_id)
    else:
        raise ValueError(f"Backend non supportato: {backend}")

    return Runner(
        agent=root_agent,
        app_name=app_name,
        session_service=session_service,
        memory_service=memory_service,
    )
