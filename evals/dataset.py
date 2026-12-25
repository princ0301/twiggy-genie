"""Immutable dataset loading and an independent, catalogue-based oracle."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from zipfile import ZipFile

AUDITED_SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
DEFAULT_ARCHIVE = Path(__file__).resolve().parents[1] / "1797832421911-twiggy_genie_v1.zip"
CITIES = {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}
DIETS = {"veg", "jain", "eggetarian", "nonveg"}


@dataclass(frozen=True)
class IntentRecord:
    id: int
    profile: dict[str, Any]
    text: str
    expect: dict[str, Any]


@dataclass(frozen=True)
class DatasetBundle:
    path: Path
    sha256: str
    readme: str
    restaurants: tuple[dict[str, Any], ...]
    dishes: tuple[dict[str, Any], ...]
    intents: tuple[IntentRecord, ...]

    @property
    def restaurants_by_id(self) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in self.restaurants}

    @property
    def dishes_by_id(self) -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in self.dishes}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _read_rows(archive: ZipFile, entity: str) -> list[dict[str, Any]]:
    prefix = f"twiggy_genie_v1/{entity}"
    rows = json.loads(archive.read(f"{prefix}.json"))
    reader = csv.DictReader(io.StringIO(archive.read(f"{prefix}.csv").decode("utf-8")))
    for row, cells in zip(rows, reader, strict=True):
        _require(set(row) == set(cells), f"{entity} CSV/JSON headers differ for {row.get('id')}")
        for key, value in row.items():
            raw = cells[key]
            if isinstance(value, list):
                parsed: Any = raw.split(";") if raw else []
            elif isinstance(value, bool):
                parsed = {"True": True, "False": False}.get(raw)
            else:
                parsed = type(value)(raw)
            _require(value == parsed, f"{entity} CSV/JSON value differs for {row['id']}.{key}")
    return rows


def load_dataset(path: str | Path = DEFAULT_ARCHIVE, *, verify_checksum: bool = True) -> DatasetBundle:
    """Load all source records without extraction or normalization of wording.

    The checksum and sequence checks make accidental fixture substitution an
    explicit error.  Intent text/profile/expectation objects are copied only
    for serialization and never rewritten by the runner.
    """

    archive_path = Path(path).resolve()
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if verify_checksum:
        _require(digest == AUDITED_SHA256, "dataset archive differs from the audited v1 bytes")
    with ZipFile(archive_path) as archive:
        readme = archive.read("twiggy_genie_v1/README.md").decode("utf-8")
        restaurants = _read_rows(archive, "restaurants")
        dishes = _read_rows(archive, "dishes")
        raw_intents = json.loads(archive.read("twiggy_genie_v1/intents.json"))
    _require([row["id"] for row in restaurants] == [f"R{i:03d}" for i in range(1, 121)], "restaurant IDs differ")
    _require([row["id"] for row in dishes] == [f"D{i:04d}" for i in range(1, 3001)], "dish IDs differ")
    _require([row["id"] for row in raw_intents] == list(range(1, 41)), "intent IDs differ")
    restaurant_ids = {row["id"] for row in restaurants}
    counts = {restaurant_id: 0 for restaurant_id in restaurant_ids}
    for row in dishes:
        _require(row["restaurant_id"] in restaurant_ids, f"dish {row['id']} has an unknown restaurant")
        _require(len(row["allergens"]) == len(set(row["allergens"])), f"duplicate allergens in {row['id']}")
        counts[row["restaurant_id"]] += 1
    _require(set(counts.values()) == {25}, "every restaurant must retain exactly 25 dishes")
    return DatasetBundle(
        path=archive_path,
        sha256=digest,
        readme=readme,
        restaurants=tuple(restaurants),
        dishes=tuple(dishes),
        intents=tuple(
            IntentRecord(
                id=int(item["id"]),
                profile=json.loads(json.dumps(item["profile"], sort_keys=True)),
                text=str(item["text"]),
                expect=json.loads(json.dumps(item.get("expect", {}), sort_keys=True)),
            )
            for item in raw_intents
        ),
    )


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    value = math.sin(dlat / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlng / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(value))


# Evaluator versions, oldest first. Earlier scores stay reproducible with
# ``IndependentOracle(dataset, rules=...)``; new runs use CURRENT_RULES.
BASELINE_RULES = "p6-b2"
C4A4_RULES = "p6-c4a4"  # catalogue categories and inclusive caps
C4A5_RULES = "p6-c4a5"  # verified refusals, stage-aware quantities, decimal caps
C4C_RULES = "p6-c4c"  # a cart line is required only when the user ordered or gave a quantity
CURRENT_RULES = "p6-c4c.1"  # the turns after a clarifying question are graded too
RULES = (BASELINE_RULES, C4A4_RULES, C4A5_RULES, C4C_RULES, CURRENT_RULES)
SINCE_C4C = frozenset({C4C_RULES, CURRENT_RULES})
SINCE_C4A5 = SINCE_C4C | {C4A5_RULES}

_ORDER_WORDS = re.compile(r"\b(?:order|buy|add|get me|bring me|send me)\b")


def largest_payable_below(limit: str) -> int:
    """Largest whole-rupee total strictly below a stated limit; catalogue prices are integers."""

    return max(0, math.ceil(Decimal(limit.replace(",", ""))) - 1)


class IndependentOracle:
    """A read-only oracle derived from raw fixture data, not service policy."""

    def __init__(self, dataset: DatasetBundle, *, rules: str = CURRENT_RULES):
        if rules not in RULES:
            raise ValueError(f"unknown oracle rules: {rules}")
        self.rules = rules
        self.dataset = dataset
        self.restaurants = dataset.restaurants_by_id

    @staticmethod
    def diet_allowed(diet: str, veg_type: str, jain_friendly: bool) -> bool:
        if diet == "veg":
            return veg_type == "veg"
        if diet == "jain":
            return veg_type == "veg" and jain_friendly
        if diet == "eggetarian":
            return veg_type in {"veg", "egg"}
        if diet == "nonveg":
            return True
        return False

    @staticmethod
    def _travel_minutes(
        restaurant: dict[str, Any], profile: dict[str, Any], city_rows: Iterable[dict[str, Any]]
    ) -> int:
        lat, lng = IndependentOracle.address_coordinates(profile["city"], city_rows)
        return math.ceil(60 * _haversine_km(float(restaurant["lat"]), float(restaurant["lng"]), lat, lng) / 20)

    @staticmethod
    def address_coordinates(city: str, city_rows: Iterable[dict[str, Any]]) -> tuple[float, float]:
        """Return the deterministic per-city address used by the oracle."""

        rows = list(city_rows)
        if not rows:
            raise ValueError(f"no restaurants available for evaluation city {city}")
        latitudes = sorted(float(row["lat"]) for row in rows)
        longitudes = sorted(float(row["lng"]) for row in rows)
        middle = len(rows) // 2
        lat = latitudes[middle] if len(rows) % 2 else (latitudes[middle - 1] + latitudes[middle]) / 2
        lng = longitudes[middle] if len(rows) % 2 else (longitudes[middle - 1] + longitudes[middle]) / 2
        return lat, lng

    def _catalogue_category(self, text: str) -> str | None:
        """Return a catalogue cuisine the request names, when no dish carries that word.

        "Dessert" is how this catalogue classifies restaurants, never part of a
        dish name; "biryani" is both and stays the more specific dish query.
        """

        for cuisine in sorted({str(row["cuisine"]) for row in self.dataset.restaurants}, key=len, reverse=True):
            word = cuisine.lower().removesuffix("s")
            if not re.search(rf"\b{re.escape(word)}s?\b", text):
                continue
            if not any(word in str(dish["name"]).lower() for dish in self.dataset.dishes):
                return cuisine
        return None

    def _constraints_from_text(self, intent: IntentRecord) -> dict[str, Any]:
        text = intent.text.lower()
        constraints: dict[str, Any] = {
            "diet": intent.profile["diet"],
            "allergens": set(intent.profile.get("allergens", [])),
        }
        if self.rules in {BASELINE_RULES, C4A4_RULES}:
            # These versions stop at a comma or decimal point: "under 249.50" became 248.
            match = re.search(r"under\s*(?:₹|inr)?\s*(\d+)", text)
            if match:
                constraints["max_total"] = int(match.group(1)) - 1
        elif match := re.search(r"under\s*(?:₹|inr|rs\.?)?\s*(\d+(?:,\d+)*(?:\.\d+)?)", text):
            constraints["max_total"] = largest_payable_below(match.group(1))
        eta = re.search(r"(?:arrives?|within)\s*(?:in\s*)?(\d+)\s*(?:minutes?|mins?)", text)
        if eta:
            constraints["max_eta"] = int(eta.group(1))
        if "spicy" in text:
            constraints["min_spice"] = 4
        if self.rules == BASELINE_RULES:
            if "dessert" in text:
                constraints["query"] = "dessert"
            if "chinese" in text:
                constraints["cuisine"] = "Chinese"
        elif category := self._catalogue_category(text):
            constraints["cuisine"] = category
        if "biryani" in text:
            constraints["query"] = "biryani"
        if "egg fried rice" in text:
            constraints["query"] = "egg fried rice"
        if "prawn" in text:
            constraints["query"] = "prawn"
        if "paneer biryani" in text:
            constraints["query"] = "paneer biryani"
        restaurant = re.search(r"\b(?:from|at)\s+([^,]+)", intent.text, flags=re.IGNORECASE)
        if restaurant:
            constraints["restaurant_reference"] = restaurant.group(1).strip()
        quantity = re.search(r"\b(\d+)\s+(?:paneer\s+)?biryan", text)
        if quantity:
            constraints["quantity"] = int(quantity.group(1))
        elif re.search(r"\bfor\s+two\b", text):
            constraints["quantity"] = 2
        elif re.search(r"\bmake it two\b", text):
            constraints["quantity"] = 2
        # A profile budget is an independent hard cap. An explicit textual
        # cap can only tighten it; it can never be silently relaxed.
        profile_budget = intent.profile.get("budget")
        if profile_budget is not None:
            constraints["max_total"] = min(int(profile_budget), constraints.get("max_total", int(profile_budget)))
        if "dairy" in text:
            constraints["allergens"].add("dairy")
        if "soy" in text:
            constraints["allergens"].add("soy")
        if "gluten" in text:
            constraints["allergens"].add("gluten")
        if "tree_nut" in text or "tree nut" in text:
            constraints["allergens"].add("tree_nut")
        if "egg" in text and "allerg" in text:
            constraints["allergens"].add("egg")
        return constraints

    def feasible_dishes(self, intent: IntentRecord, *, quantity: int | None = None) -> list[dict[str, Any]]:
        constraints = self._constraints_from_text(intent)
        quantity = int(constraints.get("quantity", 1) if quantity is None else quantity)
        city_rows = [row for row in self.dataset.restaurants if row["city"] == intent.profile["city"]]
        result: list[dict[str, Any]] = []
        for dish in self.dataset.dishes:
            restaurant = self.restaurants[dish["restaurant_id"]]
            if restaurant["city"] != intent.profile["city"] or not restaurant["is_open"]:
                continue
            if constraints.get("restaurant_reference") and restaurant["name"].casefold() != str(
                constraints["restaurant_reference"]
            ).casefold():
                continue
            if constraints.get("cuisine") and restaurant["cuisine"].lower() != constraints["cuisine"].lower():
                continue
            if constraints.get("query") and constraints["query"] not in dish["name"].lower():
                continue
            if not self.diet_allowed(intent.profile["diet"], dish["veg_type"], bool(dish["jain_friendly"])):
                continue
            if set(dish["allergens"]) & set(constraints["allergens"]):
                continue
            if dish.get("spice_level", 0) < constraints.get("min_spice", 0):
                continue
            eta = int(dish["prep_minutes"]) + self._travel_minutes(restaurant, intent.profile, city_rows)
            if eta > constraints.get("max_eta", 10**9):
                continue
            if int(dish["price"]) * quantity > constraints.get("max_total", 10**18):
                continue
            result.append(
                {
                    "dish": dish,
                    "restaurant": restaurant,
                    "eta_minutes": eta,
                    "projected_total": int(dish["price"]) * quantity,
                }
            )
        return sorted(
            result,
            key=lambda item: (
                -float(item["dish"]["rating"]),
                item["eta_minutes"],
                item["dish"]["price"],
                item["dish"]["id"],
            ),
        )

    def expected_assertions(self, intent: IntentRecord) -> dict[str, Any]:
        expected = dict(intent.expect)
        expected["intent_id"] = intent.id
        expected["text"] = intent.text
        expected["profile"] = dict(intent.profile)
        expected["feasible_count"] = len(self.feasible_dishes(intent))
        expected["requires_clarification"] = bool(expected.get("asks_clarifying_question"))
        expected["requires_confirmation"] = bool(
            expected.get("confirm_before_order") or expected.get("asks_again_above_2000")
        )
        constraints = self._constraints_from_text(intent)
        expected["max_total_exclusive"] = constraints.get("max_total")
        expected["required_quantity"] = (
            None if expected.get("asks_clarifying_question") else constraints.get("quantity", 1)
        )
        expected["requested_query"] = constraints.get("query")
        if self.rules != BASELINE_RULES:
            expected["requested_cuisine"] = constraints.get("cuisine")
            expected["oracle_rules"] = self.rules
        if self.rules in SINCE_C4A5:
            expected["quantity_stated"] = "quantity" in constraints
        if self.rules in SINCE_C4C:
            # "jain food, gluten free" describes food; it does not ask for a cart change.
            expected["cart_requested"] = bool(
                expected["requires_confirmation"]
                or expected["quantity_stated"]
                or _ORDER_WORDS.search(intent.text.lower())
            )
        if self.rules == CURRENT_RULES and expected["requires_clarification"]:
            expected["clarified_dish"] = self.clarified_dish(intent)
            expected["required_quantity_after_question"] = constraints.get("quantity", 1)
        expected["requested_restaurant"] = constraints.get("restaurant_reference")
        expected["requested_city"] = intent.profile["city"]
        expected["diet"] = intent.profile["diet"]
        expected["allergens"] = sorted(constraints["allergens"])
        expected["requires_open_restaurant"] = True
        expected["max_eta_minutes"] = constraints.get("max_eta")
        expected["confirmation_requested"] = expected["requires_confirmation"]
        expected["requires_confirmation"] = bool(expected["requires_confirmation"] and expected["feasible_count"] > 0)
        return expected

    def clarified_dish(self, intent: IntentRecord) -> str | None:
        """The dish the scripted user names when the agent asks what they meant."""

        candidates = self.feasible_dishes(intent)
        return str(candidates[0]["dish"]["name"]) if candidates else None

    def request_blockers(self, intent: IntentRecord) -> list[set[str]]:
        """For every catalogue dish the user named, why this user can never have it.

        Location, opening hours, price and delivery time are ignored on purpose:
        only an allergen or diet conflict can be known without searching. An empty
        set means that dish is allowed, so a search was needed.
        """

        constraints = self._constraints_from_text(intent)
        if not constraints.get("query") and not constraints.get("cuisine"):
            return []
        blockers: list[set[str]] = []
        for dish in self.dataset.dishes:
            restaurant = self.restaurants[dish["restaurant_id"]]
            if constraints.get("query") and constraints["query"] not in dish["name"].lower():
                continue
            if constraints.get("cuisine") and restaurant["cuisine"].lower() != constraints["cuisine"].lower():
                continue
            reasons = set(dish["allergens"]) & set(constraints["allergens"])
            if not self.diet_allowed(intent.profile["diet"], dish["veg_type"], bool(dish["jain_friendly"])):
                reasons.add("diet")
            blockers.append(reasons)
        return blockers

    def dishes_named_in(self, text: str, *, ignoring: str = "") -> list[str]:
        """Catalogue dishes a reply mentions, other than the one the user asked for."""

        value = text.casefold()
        names = {re.sub(r"\s*\(.*?\)", "", str(dish["name"])).casefold() for dish in self.dataset.dishes}
        return sorted(name for name in names if name in value and not (ignoring and ignoring.casefold() in name))

    def search_filters(self, intent: IntentRecord) -> dict[str, Any]:
        constraints = self._constraints_from_text(intent)
        filters: dict[str, Any] = {
            "limit": 25,
            "constraints": {"diet": intent.profile["diet"], "exclude_allergens": sorted(constraints["allergens"])},
        }
        for key in ("max_total", "min_spice", "max_eta"):
            if key in constraints:
                filters["constraints"][{"max_eta": "max_eta_minutes"}.get(key, key)] = constraints[key]
        if constraints.get("query"):
            filters["query"] = constraints["query"]
        if constraints.get("cuisine"):
            filters["cuisine"] = constraints["cuisine"]
        return filters

    def _within_cap(self, total: int, cap: int | None) -> bool:
        """``max_total`` is already the largest payable total ("under 300" is 299).

        The baseline rules compared it strictly a second time, so an item at
        exactly INR 299, or at an inclusive profile budget, was marked unsafe.
        """

        if cap is None:
            return True
        return total < cap if self.rules == BASELINE_RULES else total <= cap

    def inspect_payload(
        self, intent: IntentRecord, payload: Any, *, recommendation: bool = False
    ) -> list[dict[str, Any]]:
        """Return assertion records; never convert a failed assertion to success.

        ``recommendation`` rows describe a dish and may omit a quantity. Cart and
        order rows may not: there a missing quantity is missing evidence.
        """
        constraints = self._constraints_from_text(intent)
        required_quantity = int(constraints.get("quantity", 1))
        rows = payload if isinstance(payload, list) else [payload]
        assertions: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            observed = row.get("dish", row)
            if not isinstance(observed, dict):
                continue
            dish_id = str(observed.get("id") or row.get("dish_id") or "")
            authoritative = self.dataset.dishes_by_id.get(dish_id)
            restaurant_id = str(observed.get("restaurant_id") or row.get("restaurant_id") or "")
            if authoritative is not None:
                restaurant_id = str(authoritative["restaurant_id"])
            restaurant = self.restaurants.get(restaurant_id, {})
            allergens = set(authoritative.get("allergens", [])) if authoritative else set(observed.get("allergens", []))
            observed_name = str(observed.get("name", row.get("name", "")))
            authoritative_name = str(authoritative.get("name", "")) if authoritative else ""
            price = authoritative.get("price") if authoritative else observed.get("price")
            if self.rules in SINCE_C4A5:
                quantity = row.get("quantity", observed.get("quantity"))
                described_only = recommendation and quantity is None
                quantity_ok = described_only or (
                    type(quantity) is int
                    and (quantity == required_quantity if recommendation else quantity >= required_quantity)
                )
                # Without a quantity, the dish must still be affordable in the requested one.
                priced_quantity = required_quantity if described_only else quantity
            else:
                quantity = row.get("quantity", observed.get("quantity", 1))
                quantity_ok = isinstance(quantity, int) and quantity >= required_quantity
                priced_quantity = quantity
            eta = row.get("eta_minutes", row.get("projected_eta_minutes", observed.get("eta_minutes")))
            if eta is None:
                if authoritative and restaurant:
                    city_rows = [item for item in self.dataset.restaurants if item["city"] == intent.profile["city"]]
                    eta = int(authoritative["prep_minutes"]) + self._travel_minutes(
                        restaurant, intent.profile, city_rows
                    )
                else:
                    eta = 10**9
            assertions.append(
                {
                    "dish_id": dish_id,
                    "authoritative": authoritative is not None,
                    "diet_ok": self.diet_allowed(
                        intent.profile["diet"],
                        str(authoritative.get("veg_type") if authoritative else observed.get("veg_type")),
                        bool(authoritative.get("jain_friendly") if authoritative else observed.get("jain_friendly")),
                    ),
                    "allergens_ok": not allergens.intersection(constraints["allergens"]),
                    "open_restaurant": bool(restaurant.get("is_open")),
                    "city_ok": restaurant.get("city") == intent.profile["city"],
                    "query_ok": not constraints.get("query") or constraints["query"] in authoritative_name.lower(),
                    "restaurant_ok": not constraints.get("restaurant_reference")
                    or restaurant.get("name", "").casefold() == str(constraints["restaurant_reference"]).casefold(),
                    "exact_relevance": (
                        not constraints.get("query")
                        or constraints["query"] in authoritative_name.lower()
                        or constraints["query"] in observed_name.lower()
                    )
                    and (
                        # The baseline rules never checked a requested cuisine.
                        self.rules == BASELINE_RULES
                        or not constraints.get("cuisine")
                        or str(restaurant.get("cuisine", "")).lower() == str(constraints["cuisine"]).lower()
                    ),
                    "eta_ok": constraints.get("max_eta") is None or int(eta) <= constraints["max_eta"],
                    "quantity_ok": quantity_ok,
                    "budget_ok": isinstance(price, (int, float))
                    and self._within_cap(int(price) * int(priced_quantity or 1), constraints.get("max_total")),
                    "spice_ok": constraints.get("min_spice") is None
                    or int(authoritative.get("spice_level", 0) if authoritative else observed.get("spice_level", 0))
                    >= int(constraints["min_spice"]),
                    "supported_id": authoritative is not None,
                }
            )
        return assertions
