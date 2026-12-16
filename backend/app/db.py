"""Zapis prześwietlonych działek w PostGIS."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json

from app.config import DATABASE_URL, SCHEMA_PATH

_ready = False


def connect():
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def init_db() -> None:
    global _ready
    sql = SCHEMA_PATH.read_text(encoding="utf-8")
    with connect() as conn:
        for statement in sql.split(";"):
            if statement.strip():
                conn.execute(statement)
        conn.commit()
    _ready = True


def ensure_db() -> None:
    if not _ready:
        init_db()


def upsert_parcel(summary: dict, report: dict, wkt: str) -> None:
    ensure_db()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO parcels (
                teryt, voivodeship, county, commune, precinct, parcel_number,
                area_m2, has_mpzp, has_protected_soil, direct_public_road_access,
                neighbors_100m, rcn_median_per_m2, geom, report, analyzed_at
            )
            VALUES (
                %(teryt)s, %(voivodeship)s, %(county)s, %(commune)s, %(precinct)s, %(parcel_number)s,
                %(area_m2)s, %(has_mpzp)s, %(has_protected_soil)s, %(direct_public_road_access)s,
                %(neighbors_100m)s, %(rcn_median_per_m2)s,
                ST_Multi(ST_GeomFromText(%(wkt)s, 2180)),
                %(report)s, NOW()
            )
            ON CONFLICT (teryt) DO UPDATE SET
                voivodeship = EXCLUDED.voivodeship,
                county = EXCLUDED.county,
                commune = EXCLUDED.commune,
                precinct = EXCLUDED.precinct,
                parcel_number = EXCLUDED.parcel_number,
                area_m2 = EXCLUDED.area_m2,
                has_mpzp = EXCLUDED.has_mpzp,
                has_protected_soil = EXCLUDED.has_protected_soil,
                direct_public_road_access = EXCLUDED.direct_public_road_access,
                neighbors_100m = EXCLUDED.neighbors_100m,
                rcn_median_per_m2 = EXCLUDED.rcn_median_per_m2,
                geom = EXCLUDED.geom,
                report = EXCLUDED.report,
                analyzed_at = NOW()
            """,
            {**summary, "wkt": wkt, "report": Json(report)},
        )
        conn.commit()


def get_parcel(teryt: str) -> dict | None:
    ensure_db()
    with connect() as conn:
        row = conn.execute(
            """
            SELECT teryt, report, analyzed_at
            FROM parcels
            WHERE teryt = %s
            """,
            (teryt,),
        ).fetchone()
    if not row:
        return None
    report = row["report"]
    report["analyzed_at"] = row["analyzed_at"].isoformat()
    return report


def list_parcels(filters: dict[str, Any]) -> list[dict]:
    ensure_db()
    clauses = ["TRUE"]
    params: dict[str, Any] = {}
    if filters.get("min_area") is not None:
        clauses.append("area_m2 >= %(min_area)s")
        params["min_area"] = filters["min_area"]
    if filters.get("max_area") is not None:
        clauses.append("area_m2 <= %(max_area)s")
        params["max_area"] = filters["max_area"]
    if filters.get("max_price_m2") is not None:
        clauses.append("rcn_median_per_m2 IS NOT NULL AND rcn_median_per_m2 <= %(max_price_m2)s")
        params["max_price_m2"] = filters["max_price_m2"]
    if filters.get("only_no_mpzp"):
        clauses.append("has_mpzp = FALSE")
    if filters.get("exclude_soil_1_3"):
        clauses.append("has_protected_soil IS NOT TRUE")
    if filters.get("require_road"):
        clauses.append("direct_public_road_access = TRUE")
    if filters.get("min_neighbors") is not None:
        clauses.append("neighbors_100m IS NOT NULL AND neighbors_100m >= %(min_neighbors)s")
        params["min_neighbors"] = filters["min_neighbors"]
    query = f"""
        SELECT
            teryt, county, commune, precinct, parcel_number,
            area_m2, has_mpzp, has_protected_soil, direct_public_road_access,
            neighbors_100m, rcn_median_per_m2, analyzed_at,
            ST_X(ST_Transform(ST_Centroid(geom), 4326)) AS lon,
            ST_Y(ST_Transform(ST_Centroid(geom), 4326)) AS lat
        FROM parcels
        WHERE {" AND ".join(clauses)}
        ORDER BY analyzed_at DESC
        LIMIT 200
    """
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        if item.get("area_m2") is not None:
            item["area_m2"] = float(item["area_m2"])
        if item.get("rcn_median_per_m2") is not None:
            item["rcn_median_per_m2"] = float(item["rcn_median_per_m2"])
        if item.get("analyzed_at") is not None:
            item["analyzed_at"] = item["analyzed_at"].isoformat()
        if item.get("lon") is not None:
            item["lon"] = float(item["lon"])
        if item.get("lat") is not None:
            item["lat"] = float(item["lat"])
        result.append(item)
    return result
