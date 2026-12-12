import os
from typing import Any, Optional

import agentplatform


class AgentEngineClient:
    """Wrapper asincrono per interagire con Vertex AI Agent Engine."""

    def __init__(
        self,
        project: Optional[str] = None,
        location: Optional[str] = None,
        agent_engine_id: Optional[str] = None,
    ) -> None:
        self.project = project or os.getenv("GOOGLE_CLOUD_PROJECT", "mycalburn")
        self.location = location or os.getenv("AGENT_ENGINE_LOCATION", "europe-west8")
        self.agent_engine_id = (
            agent_engine_id or os.getenv("AGENT_ENGINE_ID", "")
        ).strip()
        self._client: Any = None
        self._remote_agent: Any = None

    @property
    def resource_name(self) -> str:
        """Restituisce il resource name completo su Vertex AI Agent Engine."""
        return (
            f"projects/{self.project}/locations/{self.location}"
            f"/reasoningEngines/{self.agent_engine_id}"
        )

    def _get_remote_agent(self) -> Any:
        if self._remote_agent is None:
            if not self.agent_engine_id:
                raise RuntimeError("AGENT_ENGINE_ID non configurato.")
            # Mantiene il riferimento al client SDK per evitare la chiusura del connettore aiohttp
            self._client = agentplatform.Client(project=self.project, location=self.location)
            self._remote_agent = self._client.runtimes.get(name=self.resource_name)
        return self._remote_agent

    async def create_session(self, user_id: str) -> str:
        """Crea una nuova sessione remota per l'utente e ne restituisce l'ID."""
        remote = self._get_remote_agent()
        sess = await remote.async_create_session(user_id=user_id)
        return str(sess["id"] if isinstance(sess, dict) else sess.id)

    async def list_sessions(self, user_id: str) -> list[dict[str, Any]]:
        """Elenca le sessioni remote esistenti per l'utente."""
        remote = self._get_remote_agent()
        resp = await remote.async_list_sessions(user_id=user_id)
        if isinstance(resp, dict):
            sessions = resp.get("sessions") or []
        else:
            sessions = getattr(resp, "sessions", None) or []
        results: list[dict[str, Any]] = []
        for item in sessions:
            if isinstance(item, dict):
                results.append(
                    {
                        "id": str(item.get("id", "")),
                        "last_update_time": item.get("lastUpdateTime")
                        or item.get("last_update_time"),
                    }
                )
            else:
                results.append(
                    {
                        "id": str(getattr(item, "id", "")),
                        "last_update_time": getattr(item, "last_update_time", None),
                    }
                )
        return results

    async def send_message(
        self,
        user_id: str,
        session_id: Optional[str],
        message: str,
    ) -> dict[str, Any]:
        """Invia un messaggio all'agente remoto e raccoglie risposta, autore e tool usati."""
        sid = session_id or await self.create_session(user_id=user_id)
        remote = self._get_remote_agent()

        reply_chunks: list[str] = []
        last_author = "mycalburn_orchestrator"
        tools_used: list[str] = []
        error_code: Optional[str] = None
        error_message: Optional[str] = None

        async for event in remote.async_stream_query(
            user_id=user_id,
            session_id=sid,
            message=message,
        ):
            if not isinstance(event, dict):
                continue
            if event.get("error_code") or event.get("error_message"):
                error_code = str(event.get("error_code") or "")
                error_message = str(event.get("error_message") or "")
            author = event.get("author")
            if author:
                last_author = str(author)
            content = event.get("content") or {}
            parts = content.get("parts") or []
            text_parts: list[str] = []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if "function_call" in part and isinstance(part["function_call"], dict):
                    tool_name = part["function_call"].get("name")
                    if tool_name and tool_name not in tools_used:
                        tools_used.append(str(tool_name))
                elif "functionCall" in part and isinstance(part["functionCall"], dict):
                    tool_name = part["functionCall"].get("name")
                    if tool_name and tool_name not in tools_used:
                        tools_used.append(str(tool_name))
                elif "text" in part and part["text"]:
                    text_parts.append(str(part["text"]))
            if text_parts:
                reply_chunks = text_parts

        if not reply_chunks and (error_code or error_message):
            if error_code == "RESOURCE_EXHAUSTED":
                raise RuntimeError(
                    "Vertex AI temporaneamente sovraccarico (429 RESOURCE_EXHAUSTED). Riprova tra qualche secondo."
                )
            detail = f"{error_code or ''}: {error_message or ''}".strip(": ")
            raise RuntimeError(detail or "Errore durante l'esecuzione dell'agente.")

        return {
            "session_id": sid,
            "reply": "\n".join(reply_chunks).strip(),
            "author": last_author,
            "tools_used": tools_used,
        }
