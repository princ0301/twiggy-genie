"""Pure policy regressions for the P3 commerce engine."""

from types import SimpleNamespace

import pytest

from backend.commerce import _dish_allowed, _haversine, effective_constraints, eta_minutes


def profile(**overrides: object) -> SimpleNamespace:
    values = {"diet": "veg", "default_budget": 500}
    values.update(overrides)
    return SimpleNamespace(**values)


def test_budget_override_replaces_profile_budget_but_explicit_cap_wins() -> None:
    result = effective_constraints(
        profile(default_budget=500),
        set(),
        {"default_override_limit": 800},
        {"max_total": 700},
    )
    assert result.max_total == 700


def test_profile_allergens_and_requested_exclusions_are_union() -> None:
    result = effective_constraints(profile(), {"peanut"}, {}, {"exclude_allergens": ["soy"]})
    assert result.exclude_allergens == ["peanut", "soy"]


def test_diet_intersection_never_weakens_profile() -> None:
    result = effective_constraints(profile(diet="veg"), set(), {}, {"diet": "nonveg"})
    assert result.diet == "veg"


def test_jain_rejects_non_jain_vegetarian_dish() -> None:
    dish = SimpleNamespace(veg_type="veg", jain_friendly=False, spice_level=3, price=100)
    constraints = effective_constraints(profile(diet="jain"), set(), {}, {})
    assert not _dish_allowed(dish, [], constraints)


def test_eta_uses_haversine_and_parallel_prep() -> None:
    restaurant = SimpleNamespace(city="Bengaluru", lat=12.9716, lng=77.5946)
    address = SimpleNamespace(city="Bengaluru", lat=12.9716, lng=77.5946)
    assert _haversine(12.9716, 77.5946, 12.9716, 77.5946) == pytest.approx(0)
    assert eta_minutes(restaurant, address, 10) == 10


def test_eta_is_null_for_missing_or_cross_city_destination() -> None:
    restaurant = SimpleNamespace(city="Bengaluru", lat=12.9716, lng=77.5946)
    assert eta_minutes(restaurant, None, 10) is None
    address = SimpleNamespace(city="Mumbai", lat=19.0760, lng=72.8777)
    assert eta_minutes(restaurant, address, 10) is None
