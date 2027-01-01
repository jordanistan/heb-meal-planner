"""Synthetic fixtures only. Tests must never touch a user's real meal history."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import pytest

from app.private.service import (
    PlanInput, LogInput, create_plan, log_meal, food_log, adherence, today,
)
from app.private.store import Store, StorageError
from app.private.web import app


@pytest.fixture
def private_store(tmp_path, monkeypatch):
    key = Fernet.generate_key().decode()
    path = tmp_path / "test.db"
    monkeypatch.setenv("MEAL_DATA_KEY", key)
    monkeypatch.setenv("MEAL_DB_PATH", str(path))
    return Store(path, key)


def plan_input():
    return PlanInput(week_start=today(), household_size=1, meal_types=["dinner"],
                     diets=["low-sodium"], anchor_meal_ids=["chicken-tacos", "chickpea-stew"],
                     budget=100, request_id="synthetic-plan")


def test_shared_plan_and_no_fake_intake(private_store):
    p = create_plan(private_store, plan_input())
    client = TestClient(app, base_url="http://localhost")
    assert client.get(f"/api/plans/{p['id']}").json() == p
    assert client.get("/api/plans").json()[0]["id"] == p["id"]
    assert client.get("/").status_code == 200
    assert client.get(f"/saved-plans/{p['id']}").status_code == 200
    assert client.get(f"/api/plans/{p['id']}/report").status_code == 200
    assert food_log(private_store, today(), today())["days"][0]["entries"] == []
    assert any("no salt added" in item["heb_query"] for item in p["shopping_list"])


def test_restart_and_encryption(private_store, monkeypatch):
    payload = LogInput(eaten_on=today(), meal_type="lunch", name="Synthetic test meal",
                       notes="secret marker for test", request_id="synthetic-food")
    e = log_meal(private_store, payload)
    reopened = Store.from_env()
    assert reopened.get("log", e["id"]) == e
    assert b"secret marker for test" not in private_store.path.read_bytes()
    assert b"Synthetic test meal" not in private_store.path.read_bytes()
    with pytest.raises(StorageError):
        Store(private_store.path, Fernet.generate_key())
    monkeypatch.delenv("MEAL_DATA_KEY")
    assert TestClient(app, base_url="http://localhost").get("/health").status_code == 503


def test_idempotency_and_conflict(private_store):
    p1 = create_plan(private_store, plan_input())
    p2 = create_plan(private_store, plan_input())
    assert p1["id"] == p2["id"]
    assert len(private_store.list("plan")) == 1
    different = plan_input().model_copy(update={"budget": 101})
    with pytest.raises(StorageError):
        create_plan(private_store, different)
    body = LogInput(eaten_on=today(), meal_type="lunch", recipe_id="chicken-tacos", request_id="log-once")
    assert log_meal(private_store, body)["id"] == log_meal(private_store, body)["id"]
    assert len(private_store.list("log")) == 1


def test_adherence_and_http_food_log(private_store):
    p = create_plan(private_store, PlanInput(week_start=today()-timedelta(days=7),
                    anchor_meal_ids=["chicken-tacos"], meal_types=["dinner"]))
    d = p["schedule"]["days"][0]["date"]
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/log", json={"eaten_on": d, "meal_type": "dinner",
                                    "recipe_id": "chicken-tacos", "servings": 1}).status_code == 200
    assert adherence(private_store, p["id"])["matched"] == 1
    assert c.get(f"/api/log?start={d}&end={d}").json()["logged_days"] == 1
    assert c.get(f"/api/log/report?start={d}&end={d}").status_code == 200
    assert c.get(f"/api/log/report?format=csv&start={d}&end={d}").status_code == 200


def test_unknown_custom_nutrition_and_csv_injection(private_store):
    client = TestClient(app, base_url="http://localhost")
    d = today().isoformat()
    result = client.post("/api/log", json={"eaten_on": d, "meal_type": "lunch",
                         "name": "=2+2", "notes": "@test", "nutrition": {"calories": 420}}).json()
    assert result["nutrition_complete"] is False
    assert client.get(f"/api/log?start={d}&end={d}").json()["incomplete_entries"] == 1
    csv = client.get(f"/api/log/report?format=csv&start={d}&end={d}").text
    assert "'=2+2" in csv and "'@test" in csv


def test_negative_inputs(private_store):
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/log", json={"eaten_on": (today()+timedelta(days=1)).isoformat(),
                  "meal_type": "dinner", "recipe_id": "chicken-tacos"}).status_code == 422
    assert c.post("/api/log", json={"eaten_on": today().isoformat(), "meal_type": "dinner",
                  "name": "test", "servings": -1}).status_code == 422
    assert c.post("/api/plans", json={"anchor_meal_ids": ["does-not-exist"]}).status_code == 422
    assert c.post("/api/plans", json={"anchor_meal_ids": ["beef-fajitas"], "diets": ["vegan"]}).status_code == 422
    assert c.get("/api/log?start=2020-01-01&end=2027-01-01").status_code == 422
    assert c.get("/api/plans/999999").status_code == 404


def test_cross_site_write_and_untrusted_host(private_store):
    c = TestClient(app, base_url="http://localhost")
    assert c.post("/api/plans", json={}, headers={"Origin":"https://evil.example"}).status_code == 403
    assert c.get("/", headers={"Host":"evil.example"}).status_code == 400
    assert c.post("/api/plans", data="{}").status_code == 415
    assert len(private_store.list("plan")) == 0


def test_actual_pages_bundle_no_demo_shim(private_store):
    c = TestClient(app, base_url="http://localhost")
    r = c.get("/heb-meal-planner/app/")
    assert r.status_code == 200
    assert "/demo/shim.js" not in r.text
    assert "/heb-meal-planner/app/_next/static/" in r.text
    assert len(c.get("/api/recipes").json()) == 175
