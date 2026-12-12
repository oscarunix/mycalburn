import asyncio
from unittest.mock import AsyncMock

import pytest
from google.adk.cli import service_registry
from google.adk.events import Event
from google.adk.memory._sqlite_memory_service import SqliteMemoryService
from google.adk.memory.vertex_ai_memory_bank_service import VertexAiMemoryBankService
from google.adk.runners import Runner
from google.adk.sessions import VertexAiSessionService
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types

from mycalburn_agents import agent, memory


def test_sqlite_session_persistence_across_restarts(tmp_path):
    db_path = tmp_path / "sessions.db"

    async def _run():
        svc1 = memory.create_session_service(db_path)
        session = await svc1.create_session(
            app_name="mycalburn_agents",
            user_id="oscar",
            session_id="sess-1",
            state={"obiettivo": "deficit-500"},
        )
        event = Event(
            invocation_id="inv-1",
            author="user",
            content=types.Content(
                role="user",
                parts=[types.Part.from_text(text="Oggi peso 95.4 kg")],
            ),
        )
        await svc1.append_event(session=session, event=event)

        # Nuova istanza del servizio sullo stesso file SQLite (simula riavvio)
        svc2 = memory.create_session_service(db_path)
        reloaded = await svc2.get_session(
            app_name="mycalburn_agents",
            user_id="oscar",
            session_id="sess-1",
        )
        assert reloaded is not None
        assert reloaded.state["obiettivo"] == "deficit-500"
        assert len(reloaded.events) == 1
        assert reloaded.events[0].content.parts[0].text == "Oggi peso 95.4 kg"

    asyncio.run(_run())


def test_sqlite_memory_persistence_and_cross_session_recall(tmp_path):
    session_db = tmp_path / "sessions.db"
    memory_db = tmp_path / "memory.db"

    async def _run():
        sess_svc = memory.create_session_service(session_db)
        session = await sess_svc.create_session(
            app_name="mycalburn_agents",
            user_id="oscar",
            session_id="sess-pref",
        )
        event = Event(
            invocation_id="inv-pref",
            author="user",
            content=types.Content(
                role="user",
                parts=[
                    types.Part.from_text(
                        text="Sono intollerante al lattosio e preferisco allenarmi la mattina"
                    )
                ],
            ),
        )
        await sess_svc.append_event(session=session, event=event)

        mem_svc1 = memory.create_memory_service(memory_db)
        await mem_svc1.add_session_to_memory(session)
        await mem_svc1.close()

        # Nuova istanza di SqliteMemoryService sullo stesso DB (cross-sessione / dopo riavvio)
        mem_svc2 = memory.create_memory_service(memory_db)
        try:
            response = await mem_svc2.search_memory(
                app_name="mycalburn_agents",
                user_id="oscar",
                query="lattosio",
            )
            assert len(response.memories) >= 1
            texts = [
                part.text
                for entry in response.memories
                for part in (entry.content.parts or [])
                if part.text
            ]
            assert any("lattosio" in t.lower() for t in texts)
        finally:
            await mem_svc2.close()

    asyncio.run(_run())


def test_salva_sessione_in_memoria_success_and_missing_service():
    async def _run():
        ctx_ok = AsyncMock()
        ctx_ok.add_session_to_memory = AsyncMock(return_value=None)
        res_ok = await agent.salva_sessione_in_memoria(ctx_ok)
        assert res_ok is None
        ctx_ok.add_session_to_memory.assert_awaited_once()

        ctx_missing = AsyncMock()
        ctx_missing.add_session_to_memory = AsyncMock(
            side_effect=ValueError("Cannot add session to memory")
        )
        res_missing = await agent.salva_sessione_in_memoria(ctx_missing)
        assert res_missing is None

    asyncio.run(_run())


def test_create_runner_wires_sqlite_services(tmp_path):
    session_db = tmp_path / "runner_sessions.db"
    memory_db = tmp_path / "runner_memory.db"

    async def _run():
        runner = memory.create_runner(
            session_db_path=session_db,
            memory_db_path=memory_db,
        )
        try:
            assert isinstance(runner, Runner)
            assert runner.agent is agent.root_agent
            assert isinstance(runner.session_service, SqliteSessionService)
            assert isinstance(runner.memory_service, SqliteMemoryService)
        finally:
            await runner.memory_service.close()

    asyncio.run(_run())


def test_build_sqlite_uri_accepted_by_adk_registry(tmp_path):
    session_uri = memory.build_sqlite_uri(tmp_path / "reg_session.db")
    memory_uri = memory.build_sqlite_uri(tmp_path / "reg_memory.db")

    async def _run():
        reg = service_registry.get_service_registry()
        sess_svc = reg.create_session_service(session_uri, agents_dir=str(tmp_path))
        mem_svc = reg.create_memory_service(memory_uri, agents_dir=str(tmp_path))
        try:
            assert isinstance(sess_svc, SqliteSessionService)
            assert isinstance(mem_svc, SqliteMemoryService)
        finally:
            await mem_svc.close()

    asyncio.run(_run())


def test_build_agent_engine_uri_accepted_by_adk_registry():
    uri = memory.build_agent_engine_uri("mycalburn", "europe-west8", "123456")
    assert uri == "agentengine://projects/mycalburn/locations/europe-west8/reasoningEngines/123456"

    reg = service_registry.get_service_registry()
    sess_svc = reg.create_session_service(uri, agents_dir=".")
    mem_svc = reg.create_memory_service(uri, agents_dir=".")
    assert isinstance(sess_svc, VertexAiSessionService)
    assert isinstance(mem_svc, VertexAiMemoryBankService)


def test_create_vertex_services_and_runner(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "mycalburn")
    monkeypatch.setenv("AGENT_ENGINE_LOCATION", "europe-west8")
    monkeypatch.setenv("AGENT_ENGINE_ID", "987654321")

    sess_svc = memory.create_vertex_session_service()
    mem_svc = memory.create_vertex_memory_service()
    runner = memory.create_runner(backend="vertex")

    assert isinstance(sess_svc, VertexAiSessionService)
    assert isinstance(mem_svc, VertexAiMemoryBankService)
    assert isinstance(runner, Runner)
    assert isinstance(runner.session_service, VertexAiSessionService)
    assert isinstance(runner.memory_service, VertexAiMemoryBankService)

    monkeypatch.delenv("AGENT_ENGINE_ID", raising=False)
    with pytest.raises(ValueError, match="AGENT_ENGINE_ID"):
        memory.create_vertex_session_service()

    with pytest.raises(ValueError, match="Backend non supportato"):
        memory.create_runner(backend="unknown")
