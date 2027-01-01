"""MCP interface for the same encrypted store as the private H-E-B planner."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from app.private.service import (
    Diet, LogInput, PlanInput, adherence, create_plan, food_log, log_meal,
    make_plan, recipe_data, search_recipes, today,
)
from app.private.store import Store
from app.planning.recipes import RECIPES_BY_ID

server = FastMCP("HEB Meal Planner", instructions=(
    "Generate plans from this app's recipes and record actual food eaten only when the user confirms it. "
    "Never infer consumption from a plan; never fabricate nutrition or clinical guidance. "
    "Prices and nutrition are estimates. No ordering or payment tools."
), host="127.0.0.1", port=8766, stateless_http=True, json_response=True)
READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)


@server.tool(annotations=READ, structured_output=True)
def find_recipes(query: str = "", cuisine: str | None = None, diets: list[Diet] | None = None,
                 limit: Annotated[int, Field(ge=1, le=50)] = 15) -> list[dict[str, Any]]:
    """Search the planner's 175 recipe catalog, including estimated nutrients and cooking steps."""
    return search_recipes(query, cuisine, diets, limit)


@server.tool(annotations=READ, structured_output=True)
def get_recipe(recipe_id: str) -> dict[str, Any]:
    """Get an exact recipe by ID."""
    if recipe_id not in RECIPES_BY_ID:
        raise ValueError("Unknown recipe ID")
    return recipe_data(RECIPES_BY_ID[recipe_id])


@server.tool(annotations=READ, structured_output=True)
def preview_meal_plan(plan: PlanInput) -> dict[str, Any]:
    """Preview a weekly meal plan, schedule and H-E-B shopping links. Does not save anything."""
    return make_plan(plan)


@server.tool(annotations=WRITE, structured_output=True)
def save_meal_plan(plan: PlanInput) -> dict[str, Any]:
    """Create and save a weekly meal plan after the user asks to save it. Does not log food eaten."""
    if not plan.request_id:
        raise ValueError("Provide a unique request_id to make retries safe")
    if plan.week_start is None:
        raise ValueError("Specify the intended week_start date")
    return create_plan(Store.from_env(), plan)


@server.tool(annotations=READ, structured_output=True)
def list_meal_plans(limit: Annotated[int, Field(ge=1, le=100)] = 20) -> list[dict[str, Any]]:
    """List saved plans with their IDs, week, recipe count and estimated grocery total."""
    return [{"id": p["id"], "week_start": p["week_start"], "estimated_total": p["estimated_total"],
             "recipe_count": len(p["meals"])} for p in Store.from_env().list("plan", limit=limit)]


@server.tool(annotations=READ, structured_output=True)
def get_meal_plan(plan_id: int) -> dict[str, Any]:
    """Retrieve a saved plan, recipes, schedule and the consolidated H-E-B shopping list."""
    plan = Store.from_env().get("plan", plan_id)
    if plan is None:
        raise ValueError("Plan not found")
    return plan


@server.tool(annotations=WRITE, structured_output=True)
def record_food_eaten(entry: LogInput) -> dict[str, Any]:
    """Record a meal the user explicitly reports eating on the given date. Never log planned meals as eaten."""
    if not entry.request_id:
        raise ValueError("Provide a unique request_id to make retries safe")
    return log_meal(Store.from_env(), entry)


@server.tool(annotations=READ, structured_output=True)
def get_food_history(start: date, end: date) -> dict[str, Any]:
    """Retrieve actual logged meals and estimated nutrition totals for a date range (up to 366 days)."""
    return food_log(Store.from_env(), start, end)


@server.tool(annotations=READ, structured_output=True)
def compare_plan_to_food_log(plan_id: int, through: date | None = None) -> dict[str, Any]:
    """Compare scheduled recipes to actual logged meals. Unlogged is unknown, not non-adherence."""
    return adherence(Store.from_env(), plan_id, through)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    args = parser.parse_args()
    Store.from_env()  # fail closed before advertising working storage
    server.run(transport=args.transport)


if __name__ == "__main__":
    main()
