"""Validate and transactionally seed the immutable v1 catalogue."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from sqlalchemy import delete
from sqlalchemy.orm import sessionmaker

from backend.config import get_settings
from backend.db import build_engine
from backend.models import Allergen, Dish, DishAllergen, Restaurant
from backend.test_database_guard import validate_disposable_test_database_url

ARCHIVE_SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"
ALLOWED_ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
ROOT = Path(__file__).resolve().parents[1]


class SeedValidationError(ValueError):
    pass


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SeedValidationError(message)


def _read_entity(archive: ZipFile, entity: str) -> list[dict]:
    prefix = f"twiggy_genie_v1/{entity}"
    rows = json.loads(archive.read(prefix + ".json"))
    csv_rows = list(csv.DictReader(io.StringIO(archive.read(prefix + ".csv").decode("utf-8"))))
    _require(len(rows) == len(csv_rows), f"{entity} JSON/CSV row count mismatch")
    for row, csv_row in zip(rows, csv_rows, strict=True):
        _require(row.keys() == csv_row.keys(), f"{entity} schema mismatch at {row.get('id')}")
        for key, value in row.items():
            raw = csv_row[key]
            if isinstance(value, list):
                parsed = raw.split(";") if raw else []
            elif isinstance(value, bool):
                parsed = {"True": True, "False": False}.get(raw)
            else:
                parsed = type(value)(raw)
            _require(parsed == value, f"{entity} value mismatch at {row['id']}.{key}")
    return rows


def read_and_validate(path: Path) -> tuple[list[dict], list[dict]]:
    _require(path.is_file(), f"dataset archive not found: {path}")
    _require(hashlib.sha256(path.read_bytes()).hexdigest() == ARCHIVE_SHA256, "unexpected dataset version")
    with ZipFile(path) as archive:
        restaurants = _read_entity(archive, "restaurants")
        dishes = _read_entity(archive, "dishes")
    _require(len(restaurants) == 120 and len(dishes) == 3000, "unexpected catalogue counts")
    restaurant_ids = [row["id"] for row in restaurants]
    dish_ids = [row["id"] for row in dishes]
    _require(restaurant_ids == [f"R{n:03d}" for n in range(1, 121)], "restaurant IDs changed")
    _require(dish_ids == [f"D{n:04d}" for n in range(1, 3001)], "dish IDs changed")
    restaurant_set = set(restaurant_ids)
    _require(set(row["restaurant_id"] for row in dishes) <= restaurant_set, "orphan restaurant FK")
    _require(
        Counter(row["restaurant_id"] for row in dishes) == {rid: 25 for rid in restaurant_ids},
        "menu size mismatch",
    )
    _require(set(a for row in dishes for a in row["allergens"]) <= ALLOWED_ALLERGENS, "unknown allergen")
    for row in restaurants:
        _require(-90 <= row["lat"] <= 90 and -180 <= row["lng"] <= 180, f"invalid coordinates {row['id']}")
        _require(0 <= row["rating"] <= 5 and 1 <= row["price_band"] <= 4, f"invalid restaurant {row['id']}")
    for row in dishes:
        _require(row["veg_type"] in {"veg", "egg", "nonveg"}, f"invalid diet {row['id']}")
        _require(
            0 <= row["spice_level"] <= 5 and row["price"] > 0 and row["prep_minutes"] > 0,
            f"invalid dish {row['id']}",
        )
        _require(0 <= row["rating"] <= 5, f"invalid dish rating {row['id']}")
    return restaurants, dishes


def seed(path: Path, session_factory=None) -> dict[str, int]:
    restaurants, dishes = read_and_validate(path)
    settings = get_settings()
    seed_engine = None
    if session_factory is None:
        target_url = settings.seed_database_url or settings.database_url
        if settings.app_env == "test":
            validate_disposable_test_database_url(target_url, settings.database_url)
        seed_settings = settings.model_copy(
            update={"database_url": target_url}
        )
        seed_engine = build_engine(seed_settings)
        session_factory = sessionmaker(bind=seed_engine, autoflush=False, expire_on_commit=False)
    try:
        with session_factory.begin() as db:
            db.execute(delete(DishAllergen))
            for slug in sorted(ALLOWED_ALLERGENS):
                db.merge(Allergen(slug=slug))
            for row in restaurants:
                db.merge(Restaurant(**row))
            # The schema has database-level foreign keys but intentionally no
            # ORM relationships. Flush parents before queuing child rows so
            # SQLAlchemy cannot emit dishes ahead of their restaurants.
            db.flush()
            for row in dishes:
                dish_data = {key: value for key, value in row.items() if key != "allergens"}
                db.merge(Dish(**dish_data))
            db.flush()
            for row in dishes:
                for slug in row["allergens"]:
                    db.merge(DishAllergen(dish_id=row["id"], slug=slug))
    finally:
        if seed_engine is not None:
            seed_engine.dispose()
    return {"restaurants": len(restaurants), "dishes": len(dishes), "allergens": len(ALLOWED_ALLERGENS)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?", default=ROOT / "1797832421911-twiggy_genie_v1.zip")
    args = parser.parse_args()
    print(json.dumps(seed(args.archive), sort_keys=True))


if __name__ == "__main__":
    main()
