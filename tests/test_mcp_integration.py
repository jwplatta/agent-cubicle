import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from cubicle import store
from sqlalchemy import create_engine


def test_orchestrator_tools_return_compact_results(monkeypatch, tmp_path):
    from cubicle import mcp_server

    attempt = {
        "id": "73acafec-1038-4c0d-8937-ce7319e377a7",
        "status": "failed",
        "assignment": {"context": "private transcript"},
        "result": {"final_response": "x" * 5000, "error": "failed"},
    }
    monkeypatch.setenv("CUBICLE_ORCHESTRATOR_MODE", "1")
    monkeypatch.setenv("CUBICLE_HOME", str(tmp_path))
    monkeypatch.setattr(mcp_server, "get_engine", lambda: None)
    monkeypatch.setattr(mcp_server.delegation, "reconcile", lambda *args: attempt)
    monkeypatch.setattr(mcp_server.delegation, "recover", lambda *args: attempt)
    for result in (
        mcp_server.get_attempt(attempt["id"]),
        mcp_server.recover_attempt(attempt["id"]),
    ):
        assert "assignment" not in result
        assert len(result["response_excerpt"]) == 1200
        assert result["error"] == "failed"


def test_mcp_stdio_exposes_assignments_and_optional_judge_without_graphs(tmp_path):
    url = f"sqlite:///{tmp_path / 'mcp.db'}"
    store.initialize_database(create_engine(url))
    env = os.environ.copy()
    env["CUBICLE_DATABASE_URL"] = url
    env["CUBICLE_HOME"] = str(tmp_path)

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "cubicle.mcp_server"], env=env
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                names = {tool.name for tool in tools.tools}
                assert {"delegate_assignment", "get_attempt", "start_attempt_review"} <= names
                assert (
                    not {"create_task", "show_graph", "create_backlog_item", "start_node"} & names
                )
                result = await session.call_tool("list_worker_models", {})
                assert not result.isError
                assert "gpt-6.1-terra" in str(result.content)

    asyncio.run(exercise())
