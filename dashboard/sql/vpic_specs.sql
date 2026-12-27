-- One row per make, model and model year: how vPIC says the car was built.
--
-- A vPIC schema is a set of VIN rules, and one schema often covers many models. Each rule (a row of pattern) has keys:
-- the VIN characters it applies to, from position 4. In the 2018 Nissan schema, AZ1C is a Leaf and AA6A a Maxima.
-- A fact belongs to a model only if both rules fit the same VIN. Without that check, the electric Leaf got a 3-litre engine.
WITH model_keys AS (
  SELECT DISTINCT upper(k.name) AS make, upper(m.name) AS model, y.model_year, p.vinschemaid, p.keys
  FROM vpic_mirror.vpic.make k
  JOIN vpic_mirror.vpic.make_model mm ON mm.makeid = k.id
  JOIN vpic_mirror.vpic.model m ON m.id = mm.modelid
  JOIN vpic_mirror.vpic.pattern p ON p.elementid = 28 AND TRY_CAST(p.attributeid AS BIGINT) = m.id
  JOIN vpic_mirror.vpic.wmi_vinschema v ON v.vinschemaid = p.vinschemaid
  JOIN vpic_mirror.vpic.wmi w ON w.id = v.wmiid
  JOIN (SELECT unnest(range(2012, 2023)) AS model_year) y ON y.model_year BETWEEN v.yearfrom AND coalesce(v.yearto, 9999)
  WHERE upper(k.name) IN ('FORD', 'CHEVROLET', 'GMC', 'RAM', 'DODGE', 'JEEP', 'CHRYSLER', 'CADILLAC', 'BUICK', 'TOYOTA', 'LEXUS', 'HONDA',
                          'ACURA', 'NISSAN', 'SUBARU', 'MAZDA', 'HYUNDAI', 'KIA', 'VOLKSWAGEN', 'AUDI', 'BMW', 'MERCEDES-BENZ', 'VOLVO', 'TESLA')
    AND w.vehicletypeid IN (SELECT id FROM vpic_mirror.vpic.vehicletype WHERE trim(name) IN ('Passenger Car', 'Truck', 'Multipurpose Passenger Vehicle (MPV)', 'Incomplete Vehicle', 'Bus'))),
-- 5 body class, 9 cylinders, 13 displacement (L), 24 fuel, 31 plant city, 75 plant country, 126 electrification, 135 turbo
facts AS (
  SELECT p.vinschemaid, p.keys, p.elementid,
         CASE p.elementid WHEN 5 THEN b.name WHEN 24 THEN f.name WHEN 75 THEN c.name ELSE p.attributeid END AS value
  FROM vpic_mirror.vpic.pattern p
  LEFT JOIN vpic_mirror.vpic.bodystyle b ON p.elementid = 5 AND b.id = TRY_CAST(p.attributeid AS INT)
  LEFT JOIN vpic_mirror.vpic.fueltype f ON p.elementid = 24 AND f.id = TRY_CAST(p.attributeid AS INT)
  LEFT JOIN vpic_mirror.vpic.country c ON p.elementid = 75 AND c.id = TRY_CAST(p.attributeid AS INT)
  WHERE p.elementid IN (5, 9, 13, 24, 31, 75, 126, 135) AND p.vinschemaid IN (SELECT vinschemaid FROM model_keys)),
-- Split keys into VIN positions 4 to 8 and, after the bar, 10 to 14. Each part is a character, a [set], # (any digit) or * (anything)
split_keys AS (
  SELECT keys, regexp_extract_all(split_part(keys, '|', 1) || '*****', '\[[^\]]*\]|.')[1:5]
               || regexp_extract_all(split_part(keys, '|', 2) || '*****', '\[[^\]]*\]|.')[1:5] AS part
  FROM (SELECT keys FROM model_keys UNION SELECT keys FROM facts)),
-- Each part becomes a bitmask of the characters it allows. Two parts fit when their masks overlap
masks AS (
  SELECT token, bit_or(CASE WHEN regexp_full_match(ch, CASE token WHEN '*' THEN '.' WHEN '#' THEN '[0-9]' ELSE token END) THEN 1::BIGINT << i ELSE 0 END) AS mask
  FROM (SELECT DISTINCT unnest(part) AS token FROM split_keys)
  CROSS JOIN (SELECT i, substr('0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ', i, 1) AS ch FROM (SELECT unnest(range(1, 37)) AS i))
  GROUP BY token),
key_masks AS (
  SELECT s.keys, list(m.mask ORDER BY s.pos) AS mask
  FROM (SELECT keys, unnest(part) AS token, generate_subscripts(part, 1) AS pos FROM split_keys) s JOIN masks m USING (token) GROUP BY s.keys),
matched AS (
  SELECT DISTINCT k.make, k.model, k.model_year, k.vinschemaid, f.elementid, f.keys, f.value
  FROM model_keys k
  JOIN facts f USING (vinschemaid)
  JOIN key_masks a ON a.keys = k.keys
  JOIN key_masks b ON b.keys = f.keys
  -- VIN position 10 (mask 6) is the model year: 2012 is C and 2022 is N. The letter I is never used
  CROSS JOIN LATERAL (SELECT 1::BIGINT << position(substr('CDEFGHJKLMN', k.model_year::INT - 2011, 1) IN '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ') AS bit) y
  WHERE a.mask[1] & b.mask[1] != 0 AND a.mask[2] & b.mask[2] != 0 AND a.mask[3] & b.mask[3] != 0 AND a.mask[4] & b.mask[4] != 0 AND a.mask[5] & b.mask[5] != 0
    AND a.mask[6] & b.mask[6] & y.bit != 0
    AND a.mask[7] & b.mask[7] != 0 AND a.mask[8] & b.mask[8] != 0 AND a.mask[9] & b.mask[9] != 0 AND a.mask[10] & b.mask[10] != 0),
-- The most common body type. A tie stays blank, because the rules alone can't tell which one is right
bodies AS (
  SELECT make, model, model_year, CASE WHEN count(*) = 1 THEN min(value) END AS body_class
  FROM (SELECT make, model, model_year, value, rank() OVER (PARTITION BY make, model, model_year ORDER BY count(*) DESC) AS place
        FROM matched WHERE elementid = 5 AND value IS NOT NULL GROUP BY make, model, model_year, value)
  WHERE place = 1 GROUP BY make, model, model_year),
-- Each size counts once, as a number: vPIC writes the same engine as 2, 2.0 and 2.00. TBD and 0 mean unknown
specs AS (
  SELECT make, model, model_year,
         round(avg(DISTINCT nullif(TRY_CAST(value AS DOUBLE), 0)) FILTER (elementid = 13), 4) AS engine_litres,
         round(avg(DISTINCT nullif(TRY_CAST(value AS DOUBLE), 0)) FILTER (elementid = 9), 4) AS cylinders,
         count(DISTINCT nullif(TRY_CAST(value AS DOUBLE), 0)) FILTER (elementid = 13) AS engine_options,
         count(DISTINCT upper(trim(value))) FILTER (elementid = 31) AS plants,
         bool_or(elementid = 135 AND value = '1') AS turbo,
         bool_or(elementid = 126 OR (elementid = 24 AND value = 'Electric')) AS electrified,
         bool_or(elementid = 75 AND value ILIKE 'UNITED STATES%') AS built_in_usa
  FROM matched GROUP BY make, model, model_year)
SELECT c.make, c.model, c.model_year, b.body_class, s.engine_litres, s.cylinders, coalesce(s.engine_options, 0) AS engine_options, coalesce(s.plants, 0) AS plants,
       coalesce(s.turbo, false) AS turbo, coalesce(s.electrified, false) AS electrified, coalesce(s.built_in_usa, false) AS built_in_usa
FROM (SELECT DISTINCT make, model, model_year FROM model_keys) c
LEFT JOIN specs s USING (make, model, model_year)
LEFT JOIN bodies b USING (make, model, model_year)
ORDER BY c.make, c.model, c.model_year
