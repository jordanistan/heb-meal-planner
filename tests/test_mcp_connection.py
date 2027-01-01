"""Exercise a real MCP stdio client, not merely Python function calls."""
import asyncio
import os
import sys
from datetime import timedelta

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.private.service import today
from app.private.web import app


def test_mcp_roundtrip_shared_with_web(tmp_path, monkeypatch):
    monkeypatch.setenv("MEAL_DATA_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("MEAL_DB_PATH", str(tmp_path / "mcp-test.db"))
    d = (today()-timedelta(days=7)).isoformat()

    async def run():
        params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server"],
                                       env=dict(os.environ), cwd=os.getcwd())
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                names = {t.name for t in (await session.list_tools()).tools}
                assert {"save_meal_plan", "record_food_eaten", "compare_plan_to_food_log"} <= names
                args = {"plan": {"week_start": d, "household_size": 1, "meal_types": ["dinner"],
                                 "anchor_meal_ids": ["chicken-tacos"], "request_id": "mcp-test-plan"}}
                preview = await session.call_tool("preview_meal_plan", args)
                assert not preview.isError, preview
                assert TestClient(app, base_url="http://localhost").get("/api/plans").json() == []
                save = await session.call_tool("save_meal_plan", args)
                assert not save.isError, save
                plan = save.structuredContent
                assert plan and plan["id"]
                assert TestClient(app, base_url="http://localhost").get(f"/api/plans/{plan['id']}").json()["id"] == plan["id"]
                empty = TestClient(app, base_url="http://localhost").get(f"/api/log?start={d}&end={d}").json()
                assert empty["logged_days"] == 0
                log_date = plan["schedule"]["days"][0]["date"]
                result = await session.call_tool("record_food_eaten", {"entry": {
                    "eaten_on": log_date, "meal_type": "dinner", "recipe_id": "chicken-tacos",
                    "request_id": "mcp-test-log"
                }})
                assert not result.isError, result
                history = TestClient(app, base_url="http://localhost").get(f"/api/log?start={log_date}&end={log_date}").json()
                assert history["days"][0]["entries"][0]["recipe_id"] == "chicken-tacos"
                matched = await session.call_tool("compare_plan_to_food_log", {"plan_id": plan["id"]})
                assert not matched.isError and matched.structuredContent["matched"] == 1

    asyncio.run(run())
