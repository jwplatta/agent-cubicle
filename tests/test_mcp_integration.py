import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from cubicle import store
from sqlalchemy import create_engine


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
