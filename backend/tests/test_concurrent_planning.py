"""Orcamento, plano do mes e metas com dois pedidos ao mesmo tempo (`race_world.interleave()`)."""

import pytest

from finance_world import World
from race_world import Races

PLAN = {"month": "2026-08", "income_amount": 5000, "invest_percent": 20, "spend_percent": 70}


@pytest.fixture()
def world(client, user):
    return World(client, user)


@pytest.fixture()
def races(app_module, monkeypatch, user):
    return Races(app_module.app, monkeypatch, user["headers"])


@pytest.fixture()
def planned(world):
    """Plano de 08/2026; setembro herda ate ganhar a primeira categoria."""
    world.call("put", "/api/monthly-plan", json=PLAN)


def budget(world, name, percent, month="2026-09"):
    return ("post", "/api/budgets", {
        "month": month, "category_id": world.category_id(name), "planned_percent": percent,
    })


def create(world, *args):
    method, path, body = budget(world, *args)
    return world.call(method, path, json=body).get_json()


def percents(world, month="2026-09"):
    rows = world.get(f"/api/budgets?month={month}")["items"]
    return {row["category_name"]: row["planned_percent"] for row in rows}


def test_two_categories_at_once_never_pass_100_percent(world, races, planned):
    first, second = races.interleave(budget(world, "Lazer", 60), budget(world, "Outros", 60))
    assert (first.status_code, second.status_code) == (400, 201)  # era 500
    assert percents(world) == {"Outros": 60}


def test_two_raises_at_once_never_pass_100_percent(world, races, planned):
    fun, other = create(world, "Lazer", 40), create(world, "Outros", 20)
    first, second = races.interleave(
        ("patch", f"/api/budgets/{fun['id']}", {"planned_percent": 80}),
        ("patch", f"/api/budgets/{other['id']}", {"planned_percent": 60}),
    )
    assert (first.status_code, second.status_code) == (400, 200)
    assert percents(world) == {"Lazer": 40, "Outros": 60}  # era 80 + 60 = 140%


def test_the_first_two_categories_of_an_inherited_month_both_stay(world, races, planned):
    create(world, "Saúde", 10, "2026-08")
    first, second = races.interleave(budget(world, "Lazer", 20), budget(world, "Outros", 20))
    assert (first.status_code, second.status_code) == (201, 201)  # era 500: o mes herdado era copiado duas vezes
    assert percents(world) == {"Saúde": 10, "Lazer": 20, "Outros": 20}


@pytest.mark.parametrize("change", ["editar", "excluir"])
def test_a_category_removed_meanwhile_is_a_404(world, races, planned, change):
    path = f"/api/budgets/{create(world, 'Lazer', 40)['id']}"
    first = ("patch", path, {"planned_percent": 50}) if change == "editar" else ("delete", path)
    late, removed = races.interleave(first, ("delete", path))
    assert (late.status_code, removed.status_code) == (404, 200)  # editar era 500


def test_copying_a_month_while_it_gains_a_category(world, races, planned):
    create(world, "Lazer", 40, "2026-08")
    copy = ("post", "/api/budgets/copy", {"from_month": "2026-08", "to_month": "2026-11"})
    copied, created = races.interleave(copy, budget(world, "Outros", 20, "2026-11"))
    assert (copied.status_code, created.status_code) == (200, 201)  # era 500
    assert percents(world, "2026-11") == {"Lazer": 40, "Outros": 20}


def test_the_plan_saved_twice_at_once_is_one_plan(world, races):
    first, second = races.interleave(
        ("put", "/api/monthly-plan", PLAN), ("put", "/api/monthly-plan", {**PLAN, "income_amount": 6000}),
    )
    assert (first.status_code, second.status_code) == (200, 200)  # era 500
    assert world.get("/api/monthly-plan?month=2026-08")["plan"]["income_amount"] == 5000


def test_two_tabs_editing_different_fields_of_a_goal_keep_both(world, races):
    goal = world.call("post", "/api/goals", json={
        "name": "Reserva", "kind": "PORTFOLIO", "target_amount": 1000,
    }).get_json()
    path = f"/api/goals/{goal['id']}"
    races.interleave(("patch", path, {"name": "Viagem"}), ("patch", path, {"target_amount": 2000}))
    [kept] = world.get("/api/goals")
    assert (kept["name"], kept["target_amount"]) == ("Viagem", 2000)  # era 1000
