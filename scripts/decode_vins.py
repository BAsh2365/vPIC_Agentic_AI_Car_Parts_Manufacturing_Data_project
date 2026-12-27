"""Decode real VINs with NHTSA's own decoder, to check dashboard/data/vpic_specs.parquet against it.

    python scripts/decode_vins.py          (a few minutes, no key needed)

Takes 200 random cars plus those the query or the name matching once got wrong, and up to 10 complaint VINs for each.
Writes one row per car to tests/expected/nhtsa_decoded_cars.csv. VINs stay in memory and are never saved.
"""
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "expected" / "nhtsa_decoded_cars.csv"
ALWAYS = ("LEAF", "E-GOLF", "E-TRON", "B-CLASS E", "AUDI E-TRON", "AUDI Q3", "C40", "BOLT", "B 250E", "3 SERIES", "5 SERIES", "PROMASTER", "CAPTIVA",
          "300C", "CHALLENGER", "CHARGER", "GTI", "GOLF GTI", "1500 CLASSIC", "CROSSTREK", "CARAVAN")
FIELDS = ("Model", "BodyClass", "DisplacementL", "Turbo", "ElectrificationLevel", "FuelTypePrimary")


def fetch(url, data=None):
    for wait in (2, 5, 15, 30, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, {"User-Agent": "python"}), timeout=120) as r:
                body = json.load(r)
            return body.get("results") or body.get("Results") or []
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):      # NHTSA answers this way when a car has no records
                return []
            if wait is None:
                raise
        except (OSError, ValueError):
            if wait is None:
                raise
        time.sleep(wait)


def vins(car):
    make, model, year = car
    rows = fetch("https://api.nhtsa.gov/complaints/complaintsByVehicle?" + urllib.parse.urlencode(dict(make=make, model=model, modelYear=year)))
    found = sorted({v[:11] for r in rows if len(v := (r.get("vin") or "").strip().upper()) >= 11})
    random.Random(1).shuffle(found)
    return [(car, v) for v in found[:10]]


def decode(batch):
    text = ";".join(f"{vin},{car[2]}" for car, vin in batch)
    rows = fetch("https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVINValuesBatch/", urllib.parse.urlencode(dict(format="json", data=text)).encode())
    assert len(rows) == len(batch)
    return [(*car, *(r.get(f) or None for f in FIELDS)) for (car, _), r in zip(batch, rows)]


def summarize(db):
    """One row per car. Expects a table `decoded` with one row per VIN."""
    return db.sql("""
        SELECT make, model, model_year, count(*) AS vins,
               min(TRY_CAST(d_DisplacementL AS DOUBLE)) AS litres_min, max(TRY_CAST(d_DisplacementL AS DOUBLE)) AS litres_max,
               bool_and(coalesce(d_ElectrificationLevel LIKE 'BEV%', false)) AS all_electric,
               bool_or(coalesce(d_ElectrificationLevel, '') NOT IN ('', 'Not Applicable') OR coalesce(d_FuelTypePrimary = 'Electric', false)) AS electrified,
               bool_or(coalesce(d_Turbo = 'Yes', false)) AS turbo, mode(d_BodyClass ORDER BY d_BodyClass) AS body_class
        FROM decoded WHERE coalesce(d_Model, '') <> '' GROUP BY make, model, model_year ORDER BY make, model, model_year""")


def main():
    cars = duckdb.sql(f"SELECT DISTINCT make, model, model_year FROM '{(ROOT / 'dashboard/data/nhtsa_complaints.parquet').as_posix()}' ORDER BY ALL").fetchall()
    chosen = sorted({*random.Random(1).sample(cars, 200), *(c for c in cars if c[1].startswith(ALWAYS))})
    with ThreadPoolExecutor(8) as pool:
        jobs = [j for group in pool.map(vins, chosen) for j in group]
        rows = [r for group in pool.map(decode, [jobs[i:i + 50] for i in range(0, len(jobs), 50)]) for r in group]
    db = duckdb.connect()
    db.execute(f"CREATE TABLE decoded (make TEXT, model TEXT, model_year INT, {', '.join(f'd_{f} TEXT' for f in FIELDS)})")
    db.executemany(f"INSERT INTO decoded VALUES ({', '.join('?' * (3 + len(FIELDS)))})", rows)
    summarize(db).write_csv(OUT.as_posix())
    print(f"{len(rows)} VINs decoded, written to {OUT}")


if __name__ == "__main__":
    main()
