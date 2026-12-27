"""Does each car get its own specs? One vPIC schema covers many models, so the VIN keys must match.
A Nissan Leaf once got the engines of every car in its schema. These tests would have caught it."""
import re

import duckdb
import pytest
from conftest import ROOT

DASH = ROOT / "dashboard"
SQL = (DASH / "sql" / "vpic_specs.sql").read_text(encoding="utf-8")
RMD = (DASH / "Part_failures_Dashboard.Rmd").read_text(encoding="utf-8")

LOOKUPS = {"make": [(1, "Nissan")], "model": [(1, "Leaf"), (2, "Maxima"), (3, "Versa")], "vehicletype": [(2, "Passenger Car")],
           "bodystyle": [(1, "Coupe"), (5, "Hatchback"), (13, "Sedan")], "fueltype": [(2, "Electric"), (4, "Gasoline")],
           "country": [(6, "UNITED STATES (USA)")]}
# (keys, element, value) in one schema, shaped like vPIC's own Nissan schema for 2018
PATTERNS = [("AZ1C", 28, "1"), ("A[AB]6A", 28, "2"), ("CN7", 28, "3"),
            ("AZ1C", 24, "2"), ("AZ1C", 126, "4"), ("***C", 5, "5"),
            ("AA6A", 13, "3.5"), ("AB6A", 13, "3.50"), ("AA6*", 9, "6"), ("**6A", 5, "13"),
            ("CN#", 13, "1.6"), ("CN7A", 13, "0"), ("CN7", 9, "TBD"), ("CN7*D", 135, "1"),
            ("CN7", 5, "1"), ("CN7A", 5, "13"), ("*****|*C", 31, "SMYRNA"), ("*****|*C", 75, "6"), ("*****|H", 31, "OLD PLANT")]


def build(patterns):
    db = duckdb.connect()
    db.execute("ATTACH ':memory:' AS vpic_mirror; CREATE SCHEMA vpic_mirror.vpic; USE vpic_mirror.vpic")
    for table, rows in LOOKUPS.items():
        db.execute(f"CREATE TABLE {table} (id INTEGER, name VARCHAR)")
        db.executemany(f"INSERT INTO {table} VALUES (?, ?)", rows)
    db.execute("CREATE TABLE make_model AS SELECT 1 AS makeid, id AS modelid FROM model")
    db.execute("CREATE TABLE wmi AS SELECT 1 AS id, 2 AS vehicletypeid")
    db.execute("CREATE TABLE wmi_vinschema AS SELECT 1 AS wmiid, 10 AS vinschemaid, 2018 AS yearfrom, 2018 AS yearto")
    db.execute("CREATE TABLE pattern (vinschemaid INTEGER, keys VARCHAR, elementid INTEGER, attributeid VARCHAR)")
    db.executemany("INSERT INTO pattern VALUES (10, ?, ?, ?)", patterns)
    rows = db.execute(SQL).fetchall()
    names = [c[0] for c in db.description]
    return {r[1]: dict(zip(names, r)) for r in rows}


@pytest.fixture(scope="module")
def cars():
    """Runs the dashboard's own cleaning and name matching, copied from the Rmd."""
    db = duckdb.connect()
    db.execute(f"CREATE TABLE vpic_specs AS FROM '{(DASH / 'data' / 'vpic_specs.parquet').as_posix()}'")
    for table in ("model_names", "complaints", "vpic_alias", "car_specs"):
        sql = re.search(rf'dbExecute\(con, "(CREATE TABLE {table}\b.*?)"\)', RMD, re.S)[1].replace("\\\\", "\\")   # R writes \\ for one backslash
        db.execute(sql.replace("'data/", f"'{(DASH / 'data').as_posix()}/"))
    db.execute(f"""CREATE TABLE decoded AS SELECT d.* REPLACE (m.name AS model)
                   FROM '{(ROOT / 'tests' / 'expected' / 'nhtsa_decoded_cars.csv').as_posix()}' d JOIN model_names m USING (make, model)""")
    return db


# ---- The query, on a small schema with known answers ----

def test_each_model_gets_only_its_own_facts():
    got = build(PATTERNS)
    leaf, maxima = got["LEAF"], got["MAXIMA"]
    assert (leaf["engine_litres"], leaf["cylinders"], leaf["engine_options"], leaf["electrified"], leaf["body_class"]) == (None, None, 0, True, "Hatchback")
    assert (maxima["engine_litres"], maxima["cylinders"], maxima["engine_options"], maxima["electrified"], maxima["body_class"]) == (3.5, 6, 1, False, "Sedan")


def test_unknown_values_and_tied_body_types_stay_blank():
    versa = build(PATTERNS)["VERSA"]
    assert (versa["engine_litres"], versa["engine_options"], versa["cylinders"], versa["body_class"], versa["turbo"]) == (1.6, 1, None, None, True)


def test_plant_and_year_come_after_the_bar():
    """H in VIN position 10 means 2017, so that plant is not a 2018 plant."""
    assert {(c["plants"], c["built_in_usa"]) for c in build(PATTERNS).values()} == {(1, True)}


def test_row_order_does_not_change_the_answer():
    assert build(PATTERNS) == build(PATTERNS[::-1])


# ---- The real cars, against NHTSA's own decoder (tests/expected/nhtsa_decoded_cars.csv) ----

def test_no_leaf_has_an_engine(cars):
    n, engines = cars.execute("SELECT count(*), count(engine_litres) + count(cylinders) + sum(engine_options) FROM car_specs WHERE model LIKE 'LEAF%'").fetchone()
    assert n == 11 and engines == 0


def test_cars_that_decode_as_electric_have_no_engine(cars):
    checked = cars.execute("SELECT count(*) FROM decoded JOIN car_specs USING (make, model, model_year) WHERE all_electric AND vpic_model IS NOT NULL").fetchone()[0]
    wrong = cars.execute("""SELECT make, model, model_year FROM decoded JOIN car_specs USING (make, model, model_year)
                            WHERE all_electric AND (engine_litres IS NOT NULL OR cylinders IS NOT NULL OR NOT car_specs.electrified)""").fetchall()
    assert checked >= 30 and wrong == []


def test_electric_versions_do_not_get_the_gas_engine(cars):
    """vPIC files a Niro Electric under Niro, next to the gas version."""
    rows = cars.execute("SELECT count(*), count(engine_litres), bool_and(electrified) FROM car_specs WHERE regexp_matches(model, '(ELECTRIC| EV|BEV|E-CELL)( |$)')").fetchone()
    assert rows[0] >= 25 and rows[1:] == (0, True)


@pytest.mark.parametrize("field, least", [("electrified", 0.9), ("turbo", 0.9), ("body_class", 0.9)])
def test_specs_agree_with_nhtsa(cars, field, least):
    n, share = cars.execute(f"""SELECT count(*), avg((s.{field} = d.{field})::INT) FROM decoded d JOIN car_specs s USING (make, model, model_year)
                                WHERE s.vpic_model IS NOT NULL AND s.{field} IS NOT NULL""").fetchone()
    assert n > 100 and share >= least, f"{field}: {share:.1%} of {n} cars agree"


@pytest.mark.parametrize("make, model, year, vpic_model", [
    ("BMW", "3 SERIES", 2020, "3 SERIES"), ("BMW", "328XI", 2014, "328I"), ("CHEVROLET", "BOLT", 2017, "BOLT EV"), ("CHEVROLET", "CAPTIVA", 2014, "CAPTIVA SPORT"),
    ("RAM", "PROMASTER", 2018, "PROMASTER"), ("RAM", "1500", 2012, "RAM"), ("VOLKSWAGEN", "GTI", 2019, "GOLF GTI"), ("DODGE", "CARAVAN", 2014, "GRAND CARAVAN"),
    ("CHRYSLER", "300C", 2013, "300"), ("AUDI", "Q3", 2022, "Q3"), ("SUBARU", "CROSSTREK", 2013, "XV CROSSTREK"), ("MERCEDES-BENZ", "AMG GLC43", 2021, "GLC-CLASS")])
def test_cars_with_another_name_in_vpic_are_found(cars, make, model, year, vpic_model):
    """NHTSA and vPIC name these cars differently. The matches were checked by decoding complaint VINs."""
    assert cars.execute("SELECT vpic_model FROM car_specs WHERE make = ? AND model = ? AND model_year = ?", [make, model, year]).fetchall() == [(vpic_model,)]


def test_few_cars_stay_unmatched(cars):
    """What is left is mostly motorcycles, heavy trucks and impossible model years."""
    missing, total = cars.execute("SELECT count(*) FILTER (vpic_model IS NULL), count(*) FROM car_specs").fetchone()
    assert missing < 0.05 * total


def test_gas_cars_are_not_marked_electrified(cars):
    wrong = cars.execute("""SELECT make, model, model_year FROM car_specs WHERE electrified AND
        (make IN ('DODGE', 'RAM') OR (make = 'CHRYSLER' AND regexp_matches(model, '^(200|300)')) OR model LIKE 'GOLF%' OR model LIKE 'GTI%')""").fetchall()
    assert wrong == []
    assert cars.execute("SELECT count(*) FROM car_specs WHERE turbo AND (model LIKE 'CHALLENGER%' OR model LIKE 'CHARGER%' OR model LIKE '300%' AND make = 'CHRYSLER')").fetchone() == (0,)


def test_names_that_say_hybrid_are_electrified(cars):
    n, share = cars.execute("SELECT count(*), avg(electrified::INT) FROM car_specs WHERE regexp_matches(model, 'HYBRID|PHEV|ETRON|E-TRON|ENERGI')").fetchone()
    assert n > 50 and share == 1


def test_each_model_has_one_spelling(cars):
    assert cars.execute("SELECT make, list(DISTINCT model) FROM complaints GROUP BY make, replace(replace(model, ' ', ''), '-', '') HAVING count(DISTINCT model) > 1").fetchall() == []
    assert cars.execute("SELECT count(DISTINCT model) FROM complaints WHERE make = 'LEXUS' AND model IN ('ES350', 'ES 350')").fetchone() == (1,)


def test_later_complaints_do_not_move_earlier_ones(cars):
    """Drop everything filed from 2025 on: the older complaints must stay with the same car."""
    sql = re.search(r'dbExecute\(con, "(CREATE TABLE complaints\b.*?)"\)', RMD, re.S)[1].replace("'data/", f"'{(DASH / 'data').as_posix()}/")
    cars.execute(sql.replace("CREATE TABLE complaints", "CREATE OR REPLACE TEMP TABLE early").replace("filed IS NOT NULL", "filed < DATE '2025-01-01'"))
    assert cars.execute("SELECT count(*) FROM early JOIN complaints c USING (odi_number) WHERE (early.make, early.model, early.model_year) <> (c.make, c.model, c.model_year)").fetchone() == (0,)
