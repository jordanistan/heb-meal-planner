"""Shared meal planning and factual logging service; no fabricated intake."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import os
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.planning import mapping, nutrition
from app.planning.planner import PlanRequest, generate_plan
from app.planning.recipes import (
    CORE_IDS, DIET_TAGS, NUTRITION_FILTERS, PROTEIN_KEYWORDS, RECIPES, RECIPES_BY_ID,
    cooking_method, matches_diet, matches_diets, proteins_in,
)
from .store import Store

MealType = Literal["breakfast", "lunch", "dinner", "snack"]
PlanMeal = Literal["breakfast", "lunch", "dinner"]
Equipment = Literal["stovetop", "oven", "air-fryer", "microwave", "blender"]
Diet = Literal["vegetarian", "vegan", "gluten-free", "pescatarian", "low-calorie",
               "high-protein", "low-carb", "low-sodium", "no-added-sugar",
               "chicken", "beef", "pork", "seafood", "turkey"]
RequestID = Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$")]
MAX_DAYS = 366


def today() -> date:
    return datetime.now(ZoneInfo(os.environ.get("MEAL_TIMEZONE", "America/Chicago"))).date()


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


class PlanInput(Input):
    household_size: int = Field(default=1, ge=1, le=12)
    meal_types: list[PlanMeal] = Field(default_factory=lambda: ["dinner"], min_length=1, max_length=3)
    cuisines: list[str] | None = Field(default=None, max_length=12)
    diets: list[Diet] | None = Field(default=None, max_length=12)
    diet: Diet | None = None
    anchor_meal_ids: list[str] | None = Field(default=None, max_length=21)
    pantry_exclude: list[str] | None = Field(default=None, max_length=100)
    budget: float | None = Field(default=None, gt=0, le=100000)
    fulfillment: Literal["pickup", "delivery"] = "pickup"
    kitchen: list[Equipment] | None = Field(default=None, max_length=5)
    stove: Literal["electric", "gas", "induction", "none"] | None = None
    week_start: date | None = None
    request_id: RequestID | None = None


class LogInput(Input):
    eaten_on: date
    meal_type: MealType
    recipe_id: str | None = Field(default=None, max_length=100)
    name: str | None = Field(default=None, max_length=250)
    servings: float = Field(default=1, gt=0, le=20)
    nutrition: dict[str, Annotated[float, Field(ge=0, le=100000)]] | None = None
    notes: str | None = Field(default=None, max_length=2000)
    request_id: RequestID | None = None

    @model_validator(mode="after")
    def validate_meal(self):
        if self.eaten_on > today():
            raise ValueError("Food logs cannot be dated in the future")
        if not self.recipe_id and not self.name:
            raise ValueError("Provide a recipe ID or the actual food name")
        if self.recipe_id and self.nutrition is not None:
            raise ValueError("Use a custom food entry for changed nutrition")
        if self.nutrition and not set(self.nutrition) <= set(nutrition.NUTRIENTS):
            raise ValueError("Unknown nutrition field")
        return self


def recipe_data(recipe) -> dict:
    filters = (*sorted(DIET_TAGS), "pescatarian", *NUTRITION_FILTERS, "no-added-sugar")
    return {
        "id": recipe.id, "name": recipe.name, "cuisine": recipe.cuisine,
        "diets": list(recipe.diets), "core": recipe.id in CORE_IDS, "servings": recipe.base_servings,
        "ingredients": [{"name": i.name, "quantity": i.quantity, "unit": i.unit, "department": i.department}
                        for i in recipe.ingredients],
        "steps": list(recipe.steps), "equipment": list(recipe.equipment),
        "alternatives": [{"replaces": k, "use": s, "instructions": n} for k, s, n in recipe.alternatives],
        "nutrition": nutrition.per_serving(recipe),
        "filters": [f for f in filters if matches_diet(recipe, f)], "proteins": sorted(proteins_in(recipe)),
    }


def search_recipes(query: str = "", cuisine: str | None = None, diets: list[Diet] | None = None,
                   limit: int = 25) -> list[dict]:
    q = query.casefold()
    return [recipe_data(r) for r in RECIPES if
            (not q or q in (r.name + " " + r.id).casefold()) and
            (not cuisine or r.cuisine == cuisine) and matches_diets(r, diets)][:limit]


def _lower_sodium_links(plan: dict):
    queries = {
        "black beans": "H-E-B no salt added black beans",
        "pinto beans": "H-E-B no salt added pinto beans",
        "chickpeas": "H-E-B no salt added garbanzo beans",
        "kidney beans": "H-E-B no salt added kidney beans",
        "canned tomatoes": "H-E-B no salt added diced tomatoes",
        "chicken broth": "H-E-B unsalted chicken broth",
        "vegetable broth": "H-E-B unsalted vegetable broth",
        "chicken stock": "H-E-B unsalted chicken stock",
        "chicken breast": "H-E-B plain unseasoned boneless skinless chicken breast",
        "chicken thighs": "H-E-B plain unseasoned boneless skinless chicken thighs",
        "salmon": "H-E-B plain unseasoned salmon fillets",
        "tilapia": "H-E-B plain unseasoned tilapia fillets",
        "ground turkey": "H-E-B plain lean ground turkey",
        "greek yogurt": "H-E-B plain low fat Greek yogurt",
    }
    for item in plan["shopping_list"]:
        query = queries.get(item["ingredient"].casefold())
        if query:
            item.update(heb_query=query, deep_link=mapping.deep_link(query), brand="H-E-B", coupon=None)
    plan["shopping_note"] = "Search suggestions, not verified stock or live prices. Compare labels; no salt substitutes are assumed."


def make_plan(body: PlanInput) -> dict:
    options = body.model_dump(exclude={"request_id", "diets"})
    options["diet"] = list(dict.fromkeys([*(body.diets or []), *([body.diet] if body.diet else [])]))
    if body.stove == "none":
        options["kitchen"] = [k for k in (body.kitchen if body.kitchen is not None else ["oven", "air-fryer", "microwave", "blender"]) if k != "stovetop"]
    if not body.week_start:
        d = today()
        options["week_start"] = d + timedelta(days=(6 - d.weekday()) % 7)
    if body.anchor_meal_ids:
        if len(set(body.anchor_meal_ids)) != len(body.anchor_meal_ids):
            raise ValueError("Duplicate anchors are not supported by the planner")
        for rid in body.anchor_meal_ids:
            r = RECIPES_BY_ID.get(rid)
            if not r:
                raise ValueError(f"Unknown recipe ID: {rid}")
            if not matches_diets(r, options["diet"]):
                raise ValueError(f"Selected recipe does not meet the chosen diet filters: {rid}")
            if cooking_method(r, options["kitchen"]) is None:
                raise ValueError(f"Selected recipe cannot be made with the chosen equipment: {rid}")
    plan = generate_plan(PlanRequest(**options))
    if not plan["meals"]:
        raise ValueError("No meals match the filters")
    if "low-sodium" in options["diet"]:
        _lower_sodium_links(plan)
    plan["nutrition_note"] = "Estimated nutrition, not medical advice or exact product labels."
    # The engine's example coupon claims do not apply to live checkout prices.
    plan["pricing_note"] = "Sample H-E-B price estimates and deals only; no order placed."
    return plan


def create_plan(store: Store, body: PlanInput) -> dict:
    plan = make_plan(body)
    return store.add("plan", plan["week_start"], plan, body.request_id, body.model_dump(mode="json"))


def log_meal(store: Store, body: LogInput) -> dict:
    if body.recipe_id:
        recipe = RECIPES_BY_ID.get(body.recipe_id)
        if not recipe:
            raise ValueError("Unknown recipe ID")
        name = recipe.name
        facts = nutrition.per_serving(recipe, body.servings)
        complete = True
        known = list(nutrition.NUTRIENTS)
    else:
        name = body.name
        supplied = body.nutrition or {}
        facts = nutrition.rounded({k: supplied.get(k, 0) * body.servings for k in nutrition.NUTRIENTS})
        known = list(supplied)
        complete = set(supplied) == set(nutrition.NUTRIENTS)
    eaten = body.eaten_on.isoformat()
    payload = {"eaten_on": eaten, "meal_type": body.meal_type, "recipe_id": body.recipe_id,
               "name": name, "servings": body.servings, "nutrition": facts, "nutrition_complete": complete, "known_nutrients": known,
               "nutrition_note": "Estimated; missing custom nutrients are unknown, not confirmed zero",
               "notes": body.notes}
    return store.add("log", eaten, payload, body.request_id, body.model_dump(mode="json"))


def food_log(store: Store, start: date, end: date) -> dict:
    if start > end or (end - start).days >= MAX_DAYS:
        raise ValueError("Date range must be between 1 and 366 days")
    entries = store.list("log", start.isoformat(), end.isoformat(), limit=10001)
    if len(entries) > 10000:
        raise ValueError("Too many food records; retrieve a shorter date range")
    grouped = {}
    for e in entries:
        grouped.setdefault(e["eaten_on"], []).append(e)
    days, average, logged = [], nutrition.zero(), 0
    for offset in range((end - start).days + 1):
        d = (start + timedelta(days=offset)).isoformat()
        items = grouped.get(d, [])
        totals = nutrition.zero()
        for e in items:
            totals = nutrition.add(totals, e["nutrition"])
        if items:
            average = nutrition.add(average, totals)
            logged += 1
        days.append({"date": d, "entries": items, "totals": nutrition.rounded(totals)})
    return {"start": start.isoformat(), "end": end.isoformat(), "days": days,
            "daily_average": nutrition.rounded({k: v / max(1, logged) for k, v in average.items()}),
            "logged_days": logged, "incomplete_entries": sum(not e.get("nutrition_complete", True) for e in entries),
            "nutrition_note": "Nutrition totals are estimates and may be incomplete; unlogged days and unknown nutrients are not evidence of zero intake."}


def adherence(store: Store, plan_id: int, through: date | None = None) -> dict:
    plan = store.get("plan", plan_id)
    if plan is None:
        raise ValueError("Plan not found")
    end = min(through or today(), today())
    start = date.fromisoformat(plan["week_start"])
    entries = store.list("log", start.isoformat(), min(end, start + timedelta(days=6)).isoformat())
    slots = []
    for day in plan["schedule"]["days"]:
        if date.fromisoformat(day["date"]) > end:
            continue
        for meal in day["meals"]:
            if not meal["id"]:
                continue
            logged = [e for e in entries if e["eaten_on"] == day["date"] and e["meal_type"] == meal["meal_type"]]
            status = ("matched" if any(e["recipe_id"] == meal["id"] for e in logged)
                      else "other_food_logged" if logged else "not_logged")
            slots.append({"date": day["date"], "meal_type": meal["meal_type"], "planned": meal["name"], "status": status})
    return {"plan_id": plan_id, "through": end.isoformat(), "slots": slots,
            "matched": sum(s["status"] == "matched" for s in slots),
            "other_food_logged": sum(s["status"] == "other_food_logged" for s in slots),
            "not_logged": sum(s["status"] == "not_logged" for s in slots),
            "note": "Matches are based on recorded recipe ID, calendar day and meal slot; unlogged meals are not evidence of non-adherence."}
