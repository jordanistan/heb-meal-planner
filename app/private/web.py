"""Private version of the Pages planner. The bundled UI uses the real API, not the demo shim."""
from __future__ import annotations

from datetime import date, timedelta
from html import escape
from pathlib import Path
import csv
import io
import os
import re
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import reports
from app.planning import coupons, nutrition
from app.planning.recipes import RECIPES, RECIPES_BY_ID
from .service import PlanInput, LogInput, adherence, create_plan, food_log, log_meal, recipe_data, today
from .store import Store, StorageError

BASE = "/heb-meal-planner/app"
STATIC = Path(os.environ.get("MEAL_STATIC_ROOT", "docs/app"))
app = FastAPI(title="HEB Meal Planner — private", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])


@app.middleware("http")
async def guard(request: Request, call_next):
    # Loopback only. Reject cross-site writes, even if browsers can send requests to localhost.
    # Do not add permissive CORS or publish this HTTP listener to the Internet.
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return Response("Cross-origin write rejected", status_code=403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return Response("Cross-site write rejected", status_code=403)
        if request.method == "POST" and request.headers.get("content-type", "").split(";")[0] != "application/json":
            return Response("JSON required", status_code=415)
        size = request.headers.get("content-length")
        if size and (not size.isdigit() or int(size) > 262144):
            return Response("Request too large", status_code=413)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def store() -> Store:
    try:
        return Store.from_env()
    except StorageError as exc:
        raise HTTPException(503, "Private storage unavailable; verify the encryption key") from exc


def run(action, *args):
    try:
        return action(*args)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except StorageError as exc:
        raise HTTPException(409, "Private data conflict or integrity error") from exc


def get_plan(plan_id: int):
    plan = store().get("plan", plan_id)
    if plan is None:
        raise HTTPException(404, "Plan not found")
    return plan


@app.get("/health")
def health():
    store()
    return {"status": "ok", "storage": "encrypted"}


@app.get("/api/recipes")
def recipes():
    return [recipe_data(r) for r in RECIPES]


@app.get("/api/recipes/{recipe_id}/steps")
def steps(recipe_id: str):
    if recipe_id not in RECIPES_BY_ID:
        raise HTTPException(404, "Recipe not found")
    r = RECIPES_BY_ID[recipe_id]
    return {"steps": list(r.steps), "source": "library" if r.steps else "unavailable"}


@app.get("/api/coupons")
def get_coupons():
    return coupons.current()


@app.post("/api/plans")
def post_plan(body: PlanInput):
    return run(create_plan, store(), body)


@app.get("/api/plans")
def list_plans():
    return store().list("plan", limit=200)


@app.get("/api/plans/{plan_id}")
def fetch_plan(plan_id: int):
    return get_plan(plan_id)


@app.get("/api/plans/{plan_id}/adherence")
def get_adherence(plan_id: int, through: date | None = None):
    get_plan(plan_id)
    return run(adherence, store(), plan_id, through)


@app.get("/api/plans/{plan_id}/report")
def plan_report(plan_id: int, download: bool = False):
    plan = get_plan(plan_id)
    headers = {"Content-Disposition": f'attachment; filename="meal-plan-{plan["week_start"]}.html"'} if download else {}
    return HTMLResponse(reports.plan_report(plan), headers=headers)


@app.post("/api/log")
def post_log(body: LogInput):
    return run(log_meal, store(), body)


@app.get("/api/log")
def load_log(start: date | None = None, end: date | None = None):
    end = end or today()
    return run(food_log, store(), start or end - timedelta(days=6), end)


@app.delete("/api/log/{entry_id}", status_code=204)
def delete_log(entry_id: int):
    if not store().delete_log(entry_id):
        raise HTTPException(404, "Entry not found")
    return Response(status_code=204)


def spreadsheet_safe(s: str) -> str:
    # Prevent custom food names/notes from executing spreadsheet formulas.
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@")) or s.startswith(("\t", "\r", "\n")) else s


@app.get("/api/log/report")
def log_report(start: date | None = None, end: date | None = None, format: str = "html",
               download: bool = False, calorie_goal: float | None = Query(default=None, gt=0, le=10000),
               name: str | None = Query(default=None, max_length=200),
               kitchen: list[str] | None = Query(default=None)):
    end = end or today()
    start = start or end - timedelta(days=6)
    result = run(food_log, store(), start, end)
    stem = f"food-log-{start}-to-{end}"
    if format == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["date", "meal_type", "food", "servings", *nutrition.NUTRIENTS, "notes", "nutrition_complete"])
        for day in result["days"]:
            for e in day["entries"]:
                known = set(e.get("known_nutrients", nutrition.NUTRIENTS if e.get("nutrition_complete", True) else []))
                writer.writerow([day["date"], e["meal_type"], spreadsheet_safe(e["name"]), e["servings"],
                                 *(e["nutrition"][k] if k in known else "" for k in nutrition.NUTRIENTS),
                                 spreadsheet_safe(e.get("notes") or ""), e.get("nutrition_complete", True)])
        return Response(buf.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'})
    if format != "html":
        raise HTTPException(422, "Use html or csv")
    report = reports.log_report(result["days"], start, end, calorie_goal, name, kitchen)
    if result["incomplete_entries"]:
        report = report.replace("<main>", "<main><p><strong>Incomplete nutrition:</strong> some custom foods have unknown nutrients. Totals may underestimate actual intake.</p>", 1)
    headers = {"Content-Disposition": f'attachment; filename="{stem}.html"'} if download else {}
    return HTMLResponse(report, headers=headers)


CSS = """body{font:16px system-ui;background:#f7f7f7;color:#202020;margin:0}
main{max-width:900px;margin:auto;padding:28px 16px}h1{color:#c8102e}a{color:#aa1129}
nav{display:flex;gap:20px;flex-wrap:wrap}section{background:white;border:1px solid #ddd;border-radius:10px;padding:18px;margin:16px 0}
li{margin:8px 0}small{color:#555}table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #eee;text-align:left;padding:10px}
@media(max-width:550px){td,th{padding:7px}}"""


def page(title: str, contents: str):
    return HTMLResponse(f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title><style>{CSS}</style><main><h1>{escape(title)}</h1><nav><a href="/">Saved plans</a><a href="{BASE}/">Open meal planner & food log</a></nav>{contents}</main></html>')


@app.get("/", response_class=HTMLResponse)
def home():
    plans = store().list("plan", limit=200)
    entries = "".join(
        f'<li><a href="/saved-plans/{p["id"]}">Week of {escape(p["week_start"])}</a> — '
        f'{len(p["meals"])} recipes · estimated ${p["estimated_total"]:.2f}</li>' for p in plans
    )
    return page("HEB Meal Planner — private",
                '<p>Your saved plans and actual food entries use the same encrypted database as the MCP server.</p>'
                '<section><h2>Saved plans</h2>' + (f"<ul>{entries}</ul>" if entries else "<p>No plans saved yet.</p>") +
                '</section><section><h2>Food log</h2><p><a href="/api/log/report">View nutrition report</a> · '
                '<a href="/api/log/report?format=csv">Export CSV</a></p><p>Log only what you ate; plans do not create food records.</p></section>')


@app.get("/saved-plans/{plan_id}", response_class=HTMLResponse)
def saved_plan(plan_id: int):
    p = get_plan(plan_id)
    a = run(adherence, store(), plan_id, None)
    rows = "".join(f'<tr><td>{escape(d["date"])}</td><td>{escape(m["meal_type"])}</td><td>{escape(m["name"] or "Open / leftovers")}</td></tr>'
                   for d in p["schedule"]["days"] for m in d["meals"])
    shopping = "".join(
        f'<li>{escape(str(i["quantity"]))} {escape(i["unit"])} {escape(i["ingredient"])} — '
        f'<a href="{escape(i["deep_link"], quote=True)}" rel="noopener noreferrer" target="_blank">Find at H-E-B</a></li>'
        for i in p["shopping_list"] if urlsplit(i["deep_link"]).scheme == "https" and urlsplit(i["deep_link"]).hostname == "www.heb.com"
    )
    return page(f'Week of {p["week_start"]}',
                f'<section><p>Estimated groceries: ${p["estimated_total"]:.2f}. Sample prices, not a checkout quote.</p>'
                f'<a href="/api/plans/{plan_id}/report">Recipes and nutrition report</a>'
                f'<p>Through today: {a["matched"]} matched · {a["other_food_logged"]} other food logged · {a["not_logged"]} not logged.</p></section>'
                f'<section><h2>Schedule</h2><table><thead><tr><th>Date</th><th>Meal</th><th>Recipe</th></tr></thead><tbody>{rows}</tbody></table></section>'
                f'<section><h2>Consolidated H-E-B shopping list</h2><ul>{shopping}</ul></section>')


@app.get(BASE)
def planner_redirect():
    return RedirectResponse(BASE + "/")


@app.get(BASE + "/", response_class=HTMLResponse)
def planner():
    # Use the actual built Pages frontend, remove the demo's in-memory API interception.
    index = STATIC / "index.html"
    if not index.is_file():
        raise HTTPException(503, "Built planner assets missing; use the full repository checkout")
    raw = index.read_text(encoding="utf-8")
    output, count = re.subn(r'<script src="[^"]*/demo/shim\.js"></script>', "", raw, count=1)
    if count != 1:
        raise HTTPException(503, "Unexpected demo bundle; refusing to serve temporary storage")
    return HTMLResponse(output)


app.mount(BASE + "/_next", StaticFiles(directory=STATIC / "_next", check_dir=False), name="planner-assets")
