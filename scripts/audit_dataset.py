"""Read-only audit of the challenge archive. Run with Python 3.10+."""
import argparse
import csv
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = "1797832421911-twiggy_genie_v1.zip"
SHA256 = "c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f"


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def read_catalogue(archive, entity):
    prefix = f"twiggy_genie_v1/{entity}"
    rows = json.loads(archive.read(prefix + ".json"))
    reader = csv.DictReader(io.StringIO(archive.read(prefix + ".csv").decode("utf-8")))
    for row, cells in zip(rows, reader, strict=True):
        require(row.keys() == cells.keys(), f"{entity} header mismatch")
        for key, value in row.items():
            raw = cells[key]
            require(value is not None and value != "", f"missing {row['id']}.{key}")
            if isinstance(value, list):
                parsed = raw.split(";") if raw else []
            elif isinstance(value, bool):
                parsed = {"True": True, "False": False}[raw]
            else:
                parsed = type(value)(raw)
            require(value == parsed, f"{row['id']}.{key} differs")
    return rows


def distribution(rows, field):
    return Counter(row[field] for row in rows)


def duplicates(rows):
    groups = defaultdict(list)
    for row in rows:
        payload = {k: v for k, v in row.items() if k != "id"}
        groups[json.dumps(payload, sort_keys=True)].append(row["id"])
    return [ids for ids in groups.values() if len(ids) > 1]


def numeric_ranges(rows, fields):
    return {key: [min(r[key] for r in rows), max(r[key] for r in rows)] for key in fields}


def audit(path):
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    require(digest == SHA256, "archive differs from the audited challenge v1 bytes")
    with ZipFile(path) as archive:
        readme = archive.read("twiggy_genie_v1/README.md").decode("utf-8")
        restaurants = read_catalogue(archive, "restaurants")
        dishes = read_catalogue(archive, "dishes")
        intents = json.loads(archive.read("twiggy_genie_v1/intents.json"))
        members = archive.namelist()
    for rows, prefix, width, count in [(restaurants, "R", 3, 120), (dishes, "D", 4, 3000)]:
        require([r["id"] for r in rows] == [f"{prefix}{n:0{width}}" for n in range(1, count + 1)],
                f"{prefix} ID sequence")
    by_id = {r["id"]: r for r in restaurants}
    counts = distribution(dishes, "restaurant_id")
    require(counts == {rid: 25 for rid in by_id}, "restaurant foreign keys or menu sizes")
    require([i["id"] for i in intents] == list(range(1, 41)), "intent ID sequence")
    require(all(len(d["allergens"]) == len(set(d["allergens"])) for d in dishes),
            "duplicate allergen in dish")
    departures = {r["id"]: r["description"] for r in restaurants if r["description"] !=
                  f"{r['cuisine']} favourites in {r['city']}, cooked fresh."}
    return {
        "sha256": digest, "members": members, "readme": readme,
        "counts": [len(restaurants), len(dishes), len(intents)],
        "schema_types": {name: {k: sorted({type(r[k]).__name__ for r in rows}) for k in rows[0]}
                         for name, rows in [("restaurant", restaurants), ("dish", dishes),
                                            ("intent", intents)]},
        "restaurants": {k: distribution(restaurants, k) for k in
                        ["city", "is_open", "open_hours", "cuisine", "price_band"]},
        "open_by_city": distribution([r for r in restaurants if r["is_open"]], "city"),
        "closed_ids": [r["id"] for r in restaurants if not r["is_open"]],
        "restaurant_ranges": numeric_ranges(restaurants, ["lat", "lng", "rating"]),
        "unique_restaurant_names": len({r["name"] for r in restaurants}),
        "dishes": {k: distribution(dishes, k) for k in ["veg_type", "jain_friendly", "spice_level"]},
        "jain_categories": distribution([d for d in dishes if d["jain_friendly"]], "veg_type"),
        "egg_category_without_egg_label": sum(d["veg_type"] == "egg" and "egg" not in d["allergens"]
                                              for d in dishes),
        "dish_ranges": numeric_ranges(dishes, ["price", "rating", "prep_minutes"]),
        "allergens": Counter(a for d in dishes for a in d["allergens"]),
        "allergen_list_sizes": Counter(len(d["allergens"]) for d in dishes),
        "distinct_dish_names": len({d["name"] for d in dishes}),
        "distinct_restaurant_dish_names": len({(d["restaurant_id"], d["name"]) for d in dishes}),
        "duplicate_restaurants": duplicates(restaurants), "duplicate_dishes": duplicates(dishes),
        "description_departures": departures, "intents": intents,
        "profile_diets": Counter(i["profile"]["diet"] for i in intents),
        "intent_budget_ids": [i["id"] for i in intents if "budget" in i["profile"]],
        "distinct_requests": len({i["text"] for i in intents}),
        "intent_5_matches": [d["id"] for d in dishes if "paneer biryani" in d["name"].lower()
                             and by_id[d["restaurant_id"]]["city"] == "Pune"],
        "intent_6_matches": [r["id"] for r in restaurants if r["name"].lower() == "spice house 7"],
        "R007_name": by_id["R007"]["name"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, nargs="?", default=ROOT / ARCHIVE)
    print(json.dumps(audit(parser.parse_args().archive), indent=2))
