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
    for table in ("complaints", "car_specs"):
        sql = re.search(rf'dbExecute\(con, "(CREATE TABLE {table} AS.*?)"\)', RMD, re.S)[1]
        db.execute(sql.replace("'data/", f"'{(DASH / 'data').as_posix()}/"))
    db.execute(f"CREATE TABLE decoded AS FROM '{(ROOT / 'tests' / 'expected' / 'nhtsa_decoded_cars.csv').as_posix()}'")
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
    """One known exception: Volvo's vPIC rules don't say which engine codes belong to the C40."""
    checked = cars.execute("SELECT count(*) FROM decoded JOIN car_specs USING (make, model, model_year) WHERE all_electric AND vpic_model IS NOT NULL").fetchone()[0]
    wrong = cars.execute("""SELECT make, model, model_year FROM decoded JOIN car_specs USING (make, model, model_year)
                            WHERE all_electric AND (engine_litres IS NOT NULL OR cylinders IS NOT NULL OR NOT car_specs.electrified)""").fetchall()
    assert checked >= 20 and wrong == [("VOLVO", "C40 P8 RECHARGE", 2022)]


def test_electric_versions_do_not_get_the_gas_engine(cars):
    """vPIC files a Niro Electric under Niro, next to the gas version."""
    rows = cars.execute("SELECT count(*), count(engine_litres), bool_and(electrified) FROM car_specs WHERE regexp_matches(model, '(ELECTRIC| EV|BEV|E-CELL)( |$)')").fetchone()
    assert rows[0] >= 25 and rows[1:] == (0, True)


@pytest.mark.parametrize("field, least", [("electrified", 0.9), ("turbo", 0.9), ("body_class", 0.9)])
def test_specs_agree_with_nhtsa(cars, field, least):
    n, share = cars.execute(f"""SELECT count(*), avg((s.{field} = d.{field})::INT) FROM decoded d JOIN car_specs s USING (make, model, model_year)
                                WHERE s.vpic_model IS NOT NULL AND s.{field} IS NOT NULL""").fetchone()
    assert n > 100 and share >= least, f"{field}: {share:.1%} of {n} cars agree"
