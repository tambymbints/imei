from __future__ import annotations

import csv
import io
import json
import os
import re
import sqlite3
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request, send_file
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from utils import make_additional_number, normalize_imei, split_codes


APP_ROOT = Path(__file__).resolve().parent
DATA_DIR = APP_ROOT / "data"
DB_PATH = Path(os.environ.get("IMEI_DB_PATH", DATA_DIR / "produits.db"))
# The Flask service is mounted by the artifact proxy at /api. Keep this
# explicit so the standalone preview wrapper and the API routes share one URL.
BASE_PATH = "/api"

app = Flask(
    __name__,
    static_folder=str(APP_ROOT / "static"),
    template_folder=str(APP_ROOT / "templates"),
    static_url_path=f"{BASE_PATH}/static",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")


def normalize_phone_for_match(value: str) -> str:
    return "".join(char for char in value if char.isdigit())


def read_iccid_csv(uploaded_file) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    content = uploaded_file.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        raise ValueError("Le fichier CSV dépasse la taille maximale de 5 Mo.")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError("Le CSV doit être encodé en UTF-8.") from error
    if not text.strip():
        raise ValueError("Le fichier CSV est vide.")

    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    headers = {
        unicodedata.normalize("NFKD", (header or "").strip().lower())
        .encode("ascii", "ignore")
        .decode("ascii"): header
        for header in (reader.fieldnames or [])
    }
    phone_header = next(
        (headers[name] for name in ("phone", "telephone", "numero", "numero de telephone", "sim_number", "msisdn") if name in headers),
        None,
    )
    iccid_header = headers.get("iccid")
    if not phone_header or not iccid_header:
        raise ValueError("Le CSV doit contenir les colonnes « phone » et « iccid » (ou un équivalent de numéro de téléphone).")

    records: list[dict[str, Any]] = []
    invalid_rows: list[dict[str, Any]] = []
    for line, row in enumerate(reader, start=2):
        phone = (row.get(phone_header) or "").strip()
        iccid = (row.get(iccid_header) or "").strip()
        if not phone and not iccid:
            continue
        normalized_phone = normalize_phone_for_match(phone)
        if not normalized_phone or not iccid.isascii() or not iccid.isdigit():
            invalid_rows.append({"line": line, "phone": phone, "reason": "Numéro ou ICCID manquant/invalide"})
            continue
        records.append({
            "line": line,
            "phone": phone,
            "phone_key": normalized_phone,
            "iccid": iccid,
        })
        if len(records) + len(invalid_rows) > 10000:
            raise ValueError("Le CSV dépasse la limite de 10 000 lignes.")
    return records, invalid_rows


def plan_iccid_import(conn: sqlite3.Connection, records: list[dict[str, Any]], invalid_rows: list[dict[str, Any]]) -> dict[str, Any]:
    sims = conn.execute(
        """
        SELECT s.id, s.sim_number, s.iccid, s.status,
               e.additional_number, e.imei
        FROM sim_cards s
        LEFT JOIN equipments e ON e.sim_number = s.sim_number
        WHERE COALESCE(s.sim_number, '') != ''
        """
    ).fetchall()
    sims_by_phone: dict[str, list[sqlite3.Row]] = {}
    for sim in sims:
        sims_by_phone.setdefault(normalize_phone_for_match(sim["sim_number"]), []).append(sim)

    iccid_owners = {
        row["iccid"]: row["id"]
        for row in conn.execute(
            "SELECT id, iccid FROM sim_cards WHERE COALESCE(iccid, '') != ''"
        ).fetchall()
    }
    phone_counts: dict[str, int] = {}
    iccid_counts: dict[str, int] = {}
    for record in records:
        phone_counts[record["phone_key"]] = phone_counts.get(record["phone_key"], 0) + 1
        iccid_counts[record["iccid"]] = iccid_counts.get(record["iccid"], 0) + 1

    candidates: list[dict[str, Any]] = []
    already_filled = 0
    not_found = 0
    conflicts = 0
    duplicates = 0
    for record in records:
        if phone_counts[record["phone_key"]] > 1 or iccid_counts[record["iccid"]] > 1:
            duplicates += 1
            continue
        matches = sims_by_phone.get(record["phone_key"], [])
        if not matches:
            not_found += 1
            continue
        if len(matches) != 1:
            conflicts += 1
            continue
        sim = matches[0]
        if sim["iccid"]:
            if sim["iccid"] == record["iccid"]:
                already_filled += 1
            else:
                conflicts += 1
            continue
        if sim["status"] == "retired":
            conflicts += 1
            continue
        owner_id = iccid_owners.get(record["iccid"])
        if owner_id is not None and owner_id != sim["id"]:
            conflicts += 1
            continue
        candidates.append({
            "sim_id": sim["id"],
            "phone": sim["sim_number"],
            "iccid": record["iccid"],
            "line": record["line"],
            "equipment": sim["additional_number"] or sim["imei"] or "",
        })

    matched_phone_keys = {record["phone_key"] for record in records}
    missing_sims = sum(
        1 for sim in sims
        if sim["status"] != "retired"
        and not sim["iccid"]
        and normalize_phone_for_match(sim["sim_number"]) not in matched_phone_keys
    )
    return {
        "candidates": candidates,
        "summary": {
            "csv_rows": len(records) + len(invalid_rows),
            "to_complete": len(candidates),
            "already_correct": already_filled,
            "csv_numbers_not_found": not_found,
            "conflicts": conflicts,
            "duplicates": duplicates,
            "invalid_rows": len(invalid_rows),
            "app_numbers_without_csv_match": missing_sims,
        },
        "invalid_rows": invalid_rows[:20],
    }


def record_sim_history(
    conn: sqlite3.Connection,
    event_type: str,
    *,
    sim_id: int | None = None,
    sim_number: str | None = None,
    previous_sim_number: str | None = None,
    old_iccid: str | None = None,
    new_iccid: str | None = None,
    old_status: str | None = None,
    new_status: str | None = None,
    equipment_label: str | None = None,
    equipment_imei: str | None = None,
    details: str = "",
    created_at: str | None = None,
) -> None:
    actor = request.headers.get("X-Operator", "").strip()[:80] or "Opérateur local"
    conn.execute(
        """
        INSERT INTO sim_history (
            sim_id, sim_number, previous_sim_number, event_type, old_iccid, new_iccid,
            old_status, new_status, equipment_label, equipment_imei, details, actor, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            sim_id, sim_number, previous_sim_number, event_type, old_iccid, new_iccid,
            old_status, new_status, equipment_label, equipment_imei, details, actor, created_at or now_iso(),
        ),
    )


def get_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS lots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                start_code TEXT NOT NULL,
                created_at TEXT NOT NULL,
                equipment_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS equipments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                lot_id INTEGER REFERENCES lots(id) ON DELETE SET NULL,
                imei TEXT NOT NULL UNIQUE,
                additional_number TEXT NOT NULL DEFAULT '',
                sim_number TEXT UNIQUE,
                model TEXT,
                note TEXT,
                added_at TEXT NOT NULL,
                last_scan_at TEXT,
                scan_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS sim_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sim_number TEXT UNIQUE,
                iccid TEXT UNIQUE,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
            );

            CREATE TABLE IF NOT EXISTS sim_swap_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sim_number TEXT NOT NULL,
                old_iccid TEXT,
                new_iccid TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sim_swap_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sim_id INTEGER NOT NULL,
                replacement_sim_id INTEGER NOT NULL,
                sim_number TEXT NOT NULL,
                old_iccid TEXT,
                new_iccid TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL,
                completed_at TEXT
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_sim_swap_pending_line
                ON sim_swap_requests(sim_id) WHERE status = 'pending';
            CREATE UNIQUE INDEX IF NOT EXISTS idx_sim_swap_pending_card
                ON sim_swap_requests(replacement_sim_id) WHERE status = 'pending';

            CREATE TABLE IF NOT EXISTS sim_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sim_id INTEGER,
                sim_number TEXT,
                previous_sim_number TEXT,
                event_type TEXT NOT NULL,
                old_iccid TEXT,
                new_iccid TEXT,
                old_status TEXT,
                new_status TEXT,
                equipment_label TEXT,
                equipment_imei TEXT,
                details TEXT NOT NULL DEFAULT '',
                actor TEXT NOT NULL DEFAULT 'Opérateur local',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_equipments_imei ON equipments(imei);
            CREATE INDEX IF NOT EXISTS idx_equipments_additional ON equipments(additional_number);
            CREATE INDEX IF NOT EXISTS idx_equipments_sim ON equipments(sim_number);
            CREATE INDEX IF NOT EXISTS idx_sim_history_number ON sim_history(sim_number);
            CREATE INDEX IF NOT EXISTS idx_sim_history_previous_number ON sim_history(previous_sim_number);
            CREATE INDEX IF NOT EXISTS idx_sim_history_iccids ON sim_history(old_iccid, new_iccid);
            """
        )
        history_columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(sim_history)")
        }
        for column, definition in (
            ("sim_id", "INTEGER"),
            ("old_status", "TEXT"),
            ("new_status", "TEXT"),
            ("actor", "TEXT NOT NULL DEFAULT 'Opérateur local'"),
            ("old_iccid", "TEXT"),
            ("new_iccid", "TEXT"),
        ):
            if column not in history_columns:
                conn.execute(f"ALTER TABLE sim_history ADD COLUMN {column} {definition}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sim_history_card ON sim_history(sim_id, id DESC)")
        sim_columns = {
            row["name"]: row for row in conn.execute("PRAGMA table_info(sim_cards)")
        }
        status_column_added = False
        if sim_columns["sim_number"]["notnull"]:
            conn.executescript(
                """
                ALTER TABLE sim_cards RENAME TO sim_cards_legacy;
                CREATE TABLE sim_cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sim_number TEXT UNIQUE,
                    iccid TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active'
                );
                INSERT INTO sim_cards (id, sim_number, iccid, created_at, status)
                SELECT id, sim_number, iccid, created_at,
                    CASE
                        WHEN COALESCE(sim_number, '') = '' THEN 'blank'
                        ELSE 'active'
                    END
                FROM sim_cards_legacy;
                DROP TABLE sim_cards_legacy;
                """
            )
            status_column_added = True
        elif "status" not in sim_columns:
            conn.execute(
                "ALTER TABLE sim_cards ADD COLUMN status TEXT NOT NULL DEFAULT 'active'"
            )
            status_column_added = True
        conn.execute(
            """
            INSERT OR IGNORE INTO sim_cards (sim_number, iccid, created_at, status)
            SELECT sim_number, NULL, added_at, 'active'
            FROM equipments
            WHERE sim_number IS NOT NULL AND sim_number != ''
            """
        )
        if status_column_added:
            # Backfill only during this additive migration; user-selected states
            # (for example, a known-damaged card with an ICCID) must persist.
            conn.execute(
                """
                UPDATE sim_cards
                SET status = CASE
                    WHEN COALESCE(sim_number, '') = '' THEN 'blank'
                    ELSE 'active'
                END
                """
            )
        conn.execute(
            """
            UPDATE sim_history
            SET sim_id = COALESCE(
                (
                    SELECT s.id FROM sim_cards s
                    WHERE s.iccid = sim_history.new_iccid
                    LIMIT 1
                ),
                (
                    SELECT s.id FROM sim_cards s
                    WHERE s.iccid = sim_history.old_iccid
                    LIMIT 1
                ),
                (
                    SELECT s.id FROM sim_cards s
                    WHERE s.sim_number = COALESCE(sim_history.sim_number, sim_history.previous_sim_number)
                    LIMIT 1
                )
            )
            WHERE sim_id IS NULL
            """
        )
        # Keep swap events written before the general SIM activity log.
        conn.execute(
            """
            INSERT INTO sim_history (
                sim_id, sim_number, event_type, old_iccid, new_iccid, details, created_at
            )
            SELECT s.id, h.sim_number, 'card_swapped', h.old_iccid, h.new_iccid,
                   'Carte remplacée', h.created_at
            FROM sim_swap_history h
            LEFT JOIN sim_cards s ON s.sim_number = h.sim_number
            WHERE NOT EXISTS (
                SELECT 1 FROM sim_history e
                WHERE e.event_type IN ('card_swapped', 'swap_confirmed')
                  AND e.sim_number = h.sim_number
                  AND (
                      COALESCE(e.old_iccid, '') = COALESCE(h.old_iccid, '')
                      OR e.event_type = 'swap_confirmed'
                  )
                  AND e.new_iccid = h.new_iccid
                  AND e.created_at = h.created_at
            )
            """
        )
        migrate_legacy_products(conn)


def migrate_legacy_products(conn: sqlite3.Connection) -> None:
    """Bring the uploaded Tkinter database into the new searchable inventory once."""
    legacy_path = Path(__file__).resolve().parents[2] / "attached_assets" / "produits_1786898794651.db"
    if conn.execute("SELECT 1 FROM equipments LIMIT 1").fetchone():
        return
    if not legacy_path.exists():
        return
    try:
        with sqlite3.connect(legacy_path) as legacy:
            legacy.row_factory = sqlite3.Row
            rows = legacy.execute("SELECT imei, date_ajout FROM produits ORDER BY id").fetchall()
    except sqlite3.Error:
        return
    if not rows:
        return
    stamp = now_iso()
    cursor = conn.execute(
        "INSERT INTO lots (name, start_code, created_at, equipment_count) VALUES (?, ?, ?, ?)",
        ("Import historique", "LEGACY0001", stamp, len(rows)),
    )
    lot_id = cursor.lastrowid
    for index, row in enumerate(rows, start=1):
        imei = str(row["imei"]).strip()
        if not re.fullmatch(r"(?:\d{10}|\d{15})", imei):
            continue
        added_at = row["date_ajout"] or stamp
        conn.execute(
            """
            INSERT OR IGNORE INTO equipments
              (lot_id, imei, additional_number, added_at)
            VALUES (?, ?, ?, ?)
            """,
            (lot_id, imei, f"LEGACY{index:04d}", added_at),
        )
    conn.commit()


def row_to_equipment(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": row["id"],
        "lot_id": row["lot_id"],
        "imei": row["imei"],
        "additional_number": row["additional_number"],
        "sim_number": row["sim_number"] or "",
        "sim_iccid": row["sim_iccid"] or "" if "sim_iccid" in row.keys() else "",
        "model": row["model"] or "",
        "note": row["note"] or "",
        "added_at": row["added_at"],
        "last_scan_at": row["last_scan_at"] or "",
        "scan_count": row["scan_count"],
    }


@app.get(f"{BASE_PATH}/")
def home():
    return render_template("index.html", base_path=BASE_PATH)


@app.get("/")
def root_home():
    return render_template("index.html", base_path=BASE_PATH)


@app.get("/sim")
def sim_page():
    return render_template("index.html", base_path=BASE_PATH)


@app.get("/swaps")
def swaps_page():
    return render_template("index.html", base_path=BASE_PATH)


@app.get(f"{BASE_PATH}/favicon.ico")
@app.get("/favicon.ico")
def favicon():
    return "", 204


@app.get(f"{BASE_PATH}/healthz")
def healthz():
    return jsonify({"status": "ok", "service": "imei-control"})


@app.get(f"{BASE_PATH}/dashboard")
def dashboard():
    with get_db() as conn:
        stats = conn.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM equipments) AS total_equipment,
              (SELECT COUNT(*) FROM lots) AS total_lots,
              (SELECT COUNT(*) FROM equipments WHERE sim_number IS NOT NULL AND sim_number != '') AS assigned_sims,
              (SELECT COUNT(*) FROM equipments WHERE sim_number IS NULL OR sim_number = '') AS equipment_without_sim,
              (SELECT COUNT(*) FROM sim_cards) AS total_sims,
              (
                SELECT COUNT(*) FROM sim_cards s
                WHERE s.status != 'retired'
                  AND NOT EXISTS (SELECT 1 FROM equipments e WHERE e.sim_number = s.sim_number)
                  AND NOT EXISTS (
                    SELECT 1 FROM sim_swap_requests r
                    WHERE r.status = 'pending'
                      AND (r.sim_id = s.id OR r.replacement_sim_id = s.id)
                  )
              ) AS available_sims,
              (
                SELECT COUNT(*) FROM sim_cards
                WHERE status != 'retired' AND (sim_number IS NULL OR sim_number = '')
              ) AS sims_without_number,
              (
                SELECT COUNT(*) FROM sim_cards s
                WHERE s.status = 'blank'
                  AND NOT EXISTS (SELECT 1 FROM equipments e WHERE e.sim_number = s.sim_number)
                  AND NOT EXISTS (
                    SELECT 1 FROM sim_swap_requests r
                    WHERE r.status = 'pending'
                      AND (r.sim_id = s.id OR r.replacement_sim_id = s.id)
                  )
              ) AS available_blank_sims,
              (
                SELECT COUNT(*) FROM sim_cards s
                WHERE s.status = 'swappable'
                  AND NOT EXISTS (SELECT 1 FROM equipments e WHERE e.sim_number = s.sim_number)
                  AND NOT EXISTS (
                    SELECT 1 FROM sim_swap_requests r
                    WHERE r.status = 'pending'
                      AND (r.sim_id = s.id OR r.replacement_sim_id = s.id)
                  )
              ) AS available_swappable_sims,
              (
                SELECT COUNT(*) FROM sim_cards s
                WHERE s.status = 'active'
                  AND NOT EXISTS (SELECT 1 FROM equipments e WHERE e.sim_number = s.sim_number)
                  AND NOT EXISTS (
                    SELECT 1 FROM sim_swap_requests r
                    WHERE r.status = 'pending'
                      AND (r.sim_id = s.id OR r.replacement_sim_id = s.id)
                  )
              ) AS available_unassigned_active_sims,
              (SELECT COUNT(*) FROM equipments WHERE last_scan_at IS NOT NULL) AS scanned_equipment
            """
        ).fetchone()
        latest = conn.execute(
            """
            SELECT imei, additional_number, sim_number, last_scan_at
            FROM equipments
            WHERE last_scan_at IS NOT NULL
            ORDER BY last_scan_at DESC LIMIT 1
            """
        ).fetchone()
    return jsonify(
        {
            "total_equipment": stats["total_equipment"],
            "total_lots": stats["total_lots"],
            "assigned_sims": stats["assigned_sims"],
            "equipment_without_sim": stats["equipment_without_sim"],
            "total_sims": stats["total_sims"],
            "available_sims": stats["available_sims"],
            "available_blank_sims": stats["available_blank_sims"],
            "available_swappable_sims": stats["available_swappable_sims"],
            "available_unassigned_active_sims": stats["available_unassigned_active_sims"],
            "sims_without_number": stats["sims_without_number"],
            "scanned_equipment": stats["scanned_equipment"],
            "latest_scan": dict(latest) if latest else None,
        }
    )


@app.get(f"{BASE_PATH}/inventory")
def inventory():
    query = request.args.get("search", "").strip()
    limit = min(max(int(request.args.get("limit", 100)), 1), 500)
    with get_db() as conn:
        if query:
            like = f"%{query}%"
            rows = conn.execute(
                """
                SELECT e.*, l.name AS lot_name, s.iccid AS sim_iccid
                FROM equipments e
                LEFT JOIN lots l ON l.id = e.lot_id
                LEFT JOIN sim_cards s ON s.sim_number = e.sim_number
                WHERE e.imei LIKE ? OR e.additional_number LIKE ? OR COALESCE(e.sim_number, '') LIKE ?
                ORDER BY
                  CASE WHEN COALESCE(e.additional_number, '') = '' THEN 1 ELSE 0 END,
                  e.additional_number COLLATE NOCASE ASC,
                  e.imei ASC
                LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT e.*, l.name AS lot_name, s.iccid AS sim_iccid
                FROM equipments e
                LEFT JOIN lots l ON l.id = e.lot_id
                LEFT JOIN sim_cards s ON s.sim_number = e.sim_number
                ORDER BY
                  CASE WHEN COALESCE(e.additional_number, '') = '' THEN 1 ELSE 0 END,
                  e.additional_number COLLATE NOCASE ASC,
                  e.imei ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
    items = []
    for row in rows:
        item = row_to_equipment(row)
        item["lot_name"] = row["lot_name"] or "Sans lot"
        items.append(item)
    return jsonify({"items": items, "count": len(items)})


@app.get(f"{BASE_PATH}/lots")
def lots():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT l.*, MAX(e.added_at) AS latest_equipment
            FROM lots l LEFT JOIN equipments e ON e.lot_id = l.id
            GROUP BY l.id ORDER BY l.id DESC
            """
        ).fetchall()
    return jsonify({"lots": [dict(row) for row in rows]})


@app.post(f"{BASE_PATH}/lots/scan")
def scan_lot_imei():
    payload = request.get_json(silent=True) or {}
    imei = normalize_imei(str(payload.get("raw", "")), payload.get("mode", "qwerty"))
    if not imei:
        return jsonify({"status": "invalid", "message": "Scan invalide : 10 chiffres (S/N) ou 15 chiffres (IMEI) attendus."}), 400
    with get_db() as conn:
        row = conn.execute("SELECT additional_number FROM equipments WHERE imei = ?", (imei,)).fetchone()
    if row:
        return jsonify({"status": "existing", "imei": imei, "message": f"Cet identifiant existe déjà dans l’inventaire ({row['additional_number'] or 'sans étiquette'})."}), 409
    return jsonify({"status": "accepted", "imei": imei}), 200


@app.post(f"{BASE_PATH}/lots")
def create_lot():
    payload = request.get_json(silent=True) or {}
    name = (payload.get("name") or "").strip() or "Lot sans nom"
    start_code = (payload.get("start_code") or "").strip().upper()
    mode = payload.get("mode", "qwerty")
    raw_items = payload.get("items")
    if isinstance(raw_items, list):
        requested_items = [
            {"imei": str(item.get("imei", "")), "sim": str(item.get("sim", "")).strip()}
            for item in raw_items if isinstance(item, dict)
        ]
    else:
        imei_tokens = split_codes(payload.get("imeis", ""))
        sim_tokens = split_codes(payload.get("sims", ""))
        requested_items = [{"imei": raw, "sim": sim_tokens[index] if index < len(sim_tokens) else ""} for index, raw in enumerate(imei_tokens)]
    imei_tokens = [item["imei"] for item in requested_items]
    sim_tokens = [item["sim"] for item in requested_items if item["sim"]]
    if not imei_tokens:
        return jsonify({"error": "Ajoutez au moins un IMEI ou numéro de série."}), 400
    if not re.search(r"\d+", start_code):
        return jsonify({"error": "Le code de départ doit contenir des chiffres, par exemple GREY0600."}), 400

    normalized: list[str] = []
    sim_by_imei: dict[str, str] = {}
    invalid: list[str] = []
    for item in requested_items:
        raw = item["imei"]
        value = normalize_imei(raw, mode)
        if value:
            normalized.append(value)
            sim_by_imei[value] = item["sim"]
        else:
            invalid.append(raw)
    duplicates = sorted({value for value in normalized if normalized.count(value) > 1})
    normalized = sorted(set(normalized))
    if invalid:
        return jsonify({"error": f"{len(invalid)} identifiant(s) invalide(s). Chaque code doit contenir 10 chiffres (S/N) ou 15 chiffres (IMEI).", "invalid": invalid[:10]}), 400
    if duplicates:
        return jsonify({"error": "Des doublons sont présents dans les identifiants scannés.", "duplicates": duplicates[:10]}), 409

    with get_db() as conn:
        existing = {
            row["imei"]
            for row in conn.execute(
                f"SELECT imei FROM equipments WHERE imei IN ({','.join('?' for _ in normalized)})",
                normalized,
            ).fetchall()
        }
        if existing:
            return jsonify({"error": "Certains identifiants existent déjà dans l'inventaire.", "duplicates": sorted(existing)}), 409
        sim_duplicates = sorted({value for value in sim_tokens if sim_tokens.count(value) > 1})
        if sim_duplicates:
            return jsonify({"error": "Des doublons sont présents dans les numéros SIM.", "duplicates": sim_duplicates[:10]}), 409
        registered_active_sims = {
            row["sim_number"]
            for row in conn.execute(
                f"SELECT sim_number FROM sim_cards WHERE status = 'active' AND sim_number IN ({','.join('?' for _ in sim_tokens)})",
                sim_tokens,
            ).fetchall()
        } if sim_tokens else set()
        invalid_sims = sorted(set(sim_tokens) - registered_active_sims)
        if invalid_sims:
            return jsonify({
                "error": "Choisissez uniquement des numéros de SIM actifs et enregistrés.",
                "invalid": invalid_sims[:10],
            }), 409
        existing_sims = {
            row["sim_number"]
            for row in conn.execute(
                f"SELECT sim_number FROM equipments WHERE sim_number IN ({','.join('?' for _ in sim_tokens)})",
                sim_tokens,
            ).fetchall()
        } if sim_tokens else set()
        if existing_sims:
            return jsonify({"error": "Certains numéros SIM existent déjà dans l'inventaire.", "duplicates": sorted(existing_sims)}), 409

        stamp = now_iso()
        lot_cursor = conn.execute(
            "INSERT INTO lots (name, start_code, created_at, equipment_count) VALUES (?, ?, ?, ?)",
            (name, start_code, stamp, len(normalized)),
        )
        lot_id = lot_cursor.lastrowid
        for index, imei in enumerate(normalized):
            sim_number = sim_by_imei.get(imei) or None
            additional_number = make_additional_number(start_code, index)
            conn.execute(
                """
                INSERT INTO equipments (lot_id, imei, additional_number, sim_number, added_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (lot_id, imei, additional_number, sim_number, stamp),
            )
            if sim_number:
                sim = conn.execute(
                    "SELECT id, iccid, status FROM sim_cards WHERE sim_number = ?",
                    (sim_number,),
                ).fetchone()
                record_sim_history(
                    conn,
                    "gps_assigned",
                    sim_id=sim["id"] if sim else None,
                    sim_number=sim_number,
                    previous_sim_number=sim_number,
                    old_iccid=sim["iccid"] if sim else None,
                    new_iccid=sim["iccid"] if sim else None,
                    new_status=sim["status"] if sim else None,
                    equipment_label=additional_number,
                    equipment_imei=imei,
                    details="SIM associée lors de la création du lot",
                )
        conn.commit()
    return jsonify({"ok": True, "lot_id": lot_id, "count": len(normalized), "sim_count": sum(bool(sim_by_imei.get(imei)) for imei in normalized)}), 201


@app.post(f"{BASE_PATH}/equipment")
def create_equipment():
    payload = request.get_json(silent=True) or {}
    imei = normalize_imei(payload.get("imei", ""), payload.get("mode", "qwerty"))
    if not imei:
        return jsonify({"error": "L'identifiant doit contenir exactement 10 chiffres (S/N) ou 15 chiffres (IMEI)."}), 400
    with get_db() as conn:
        if conn.execute("SELECT 1 FROM equipments WHERE imei = ?", (imei,)).fetchone():
            return jsonify({"error": "Cet identifiant existe déjà."}), 409
        stamp = now_iso()
        conn.execute(
            """
            INSERT INTO equipments (imei, additional_number, model, note, added_at)
            VALUES (?, '', ?, ?, ?)
            """,
            (imei, payload.get("model", "").strip(), payload.get("note", "").strip(), stamp),
        )
        conn.commit()
    return jsonify({"ok": True, "imei": imei}), 201


@app.post(f"{BASE_PATH}/scan")
def scan():
    payload = request.get_json(silent=True) or {}
    raw = str(payload.get("raw", ""))
    imei = normalize_imei(raw, payload.get("mode", "qwerty"))
    is_numeric = raw.isascii() and raw.isdigit()
    if not imei and not is_numeric:
        return jsonify({"found": False, "status": "invalid", "message": "Code non reconnu : scannez un IMEI, un S/N ou un ICCID composé de chiffres."}), 400

    def sim_result(row):
        return jsonify({
            "found": True,
            "status": "found",
            "kind": "sim",
            "sim": {
                "id": row["id"],
                "sim_number": row["sim_number"] or "",
                "iccid": row["iccid"] or "",
                "status": row["status"],
                "status_label": {
                    "active": "Active",
                    "swappable": "Ligne à remplacer",
                    "blank": "Carte vierge",
                    "retired": "Hors service",
                }.get(row["status"], row["status"]),
                "equipment": {
                    "imei": row["imei"],
                    "additional_number": row["additional_number"],
                    "lot_name": row["lot_name"] or "Sans lot",
                } if row["imei"] else None,
            },
        })

    with get_db() as conn:
        if imei:
            row = conn.execute(
                """
                SELECT e.*, l.name AS lot_name, s.iccid AS sim_iccid
                FROM equipments e
                LEFT JOIN lots l ON l.id = e.lot_id
                LEFT JOIN sim_cards s ON s.sim_number = e.sim_number
                WHERE e.imei = ?
                """,
                (imei,),
            ).fetchone()
            if row is not None:
                stamp = now_iso()
                conn.execute(
                    "UPDATE equipments SET last_scan_at = ?, scan_count = scan_count + 1 WHERE id = ?",
                    (stamp, row["id"]),
                )
                conn.commit()
                item = row_to_equipment(row)
                item["lot_name"] = row["lot_name"] or "Sans lot"
                item["last_scan_at"] = stamp
                item["scan_count"] = (row["scan_count"] or 0) + 1
                return jsonify({"found": True, "status": "found", "kind": "equipment", "equipment": item})

        if is_numeric:
            row = conn.execute(
                """
                SELECT s.id, s.sim_number, s.iccid, s.status,
                       e.imei, e.additional_number, l.name AS lot_name
                FROM sim_cards s
                LEFT JOIN equipments e ON e.sim_number = s.sim_number
                LEFT JOIN lots l ON l.id = e.lot_id
                WHERE s.iccid = ?
                """,
                (raw.strip(),),
            ).fetchone()
            if row is not None:
                return sim_result(row)

    if imei:
        return jsonify({"found": False, "status": "not_found", "imei": imei, "message": "Identifiant introuvable dans l'inventaire."}), 404
    return jsonify({
        "found": False,
        "status": "not_found",
        "kind": "sim",
        "iccid": raw.strip(),
        "message": "Cet ICCID n’est pas encore enregistré dans le stock SIM.",
    }), 404


@app.delete(f"{BASE_PATH}/equipment/<int:equipment_id>")
def delete_equipment(equipment_id: int):
    with get_db() as conn:
        equipment = conn.execute(
            """
            SELECT e.sim_number, e.additional_number, e.imei,
                   s.id AS sim_id, s.iccid, s.status
            FROM equipments e
            LEFT JOIN sim_cards s ON s.sim_number = e.sim_number
            WHERE e.id = ?
            """,
            (equipment_id,),
        ).fetchone()
        if not equipment:
            return jsonify({"error": "Équipement introuvable."}), 404
        if equipment["sim_number"]:
            pending_swap = conn.execute(
                "SELECT 1 FROM sim_swap_requests WHERE status = 'pending' AND sim_number = ?",
                (equipment["sim_number"],),
            ).fetchone()
            if pending_swap:
                return jsonify({"error": "Une demande opérateur est en attente pour la SIM de cet équipement. Annulez-la ou confirmez-la avant de supprimer le GPS."}), 409
            record_sim_history(
                conn,
                "gps_removed",
                sim_id=equipment["sim_id"],
                sim_number=equipment["sim_number"],
                previous_sim_number=equipment["sim_number"],
                old_iccid=equipment["iccid"],
                new_iccid=equipment["iccid"],
                old_status=equipment["status"],
                new_status=equipment["status"],
                equipment_label=equipment["additional_number"],
                equipment_imei=equipment["imei"],
                details="Équipement supprimé de l’inventaire; association SIM retirée",
            )
        conn.execute("DELETE FROM equipments WHERE id = ?", (equipment_id,))
        conn.commit()
    return jsonify({"ok": True})


@app.patch(f"{BASE_PATH}/equipment/<int:equipment_id>/sim")
def update_equipment_sim(equipment_id: int):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Choisissez une SIM enregistrée."}), 400
    if "sim_id" in payload:
        sim_id = payload["sim_id"]
        if sim_id is not None and (not isinstance(sim_id, int) or isinstance(sim_id, bool)):
            return jsonify({"error": "Identifiant de SIM invalide."}), 400
    elif isinstance(payload.get("sim"), str):
        # Backwards-compatible API for existing clients.
        sim_number = payload["sim"].strip() or None
        sim_id = None
    else:
        return jsonify({"error": "Choisissez une SIM enregistrée."}), 400
    try:
        with get_db() as conn:
            equipment = conn.execute(
                "SELECT sim_number, additional_number, imei FROM equipments WHERE id = ?",
                (equipment_id,),
            ).fetchone()
            if not equipment:
                return jsonify({"error": "Équipement introuvable."}), 404
            previous_number = equipment["sim_number"]
            if equipment["sim_number"]:
                pending_swap = conn.execute(
                    """
                    SELECT 1 FROM sim_swap_requests
                    WHERE status = 'pending' AND sim_number = ?
                    """,
                    (equipment["sim_number"],),
                ).fetchone()
                if pending_swap:
                    return jsonify({
                        "error": "Une demande opérateur est en attente pour cette ligne. Annulez-la ou confirmez-la avant de modifier l’association GPS."
                    }), 409
            if "sim_id" in payload:
                if sim_id is None:
                    sim_number = None
                else:
                    sim = conn.execute(
                        "SELECT id, sim_number, iccid, status FROM sim_cards WHERE id = ?",
                        (sim_id,),
                    ).fetchone()
                    if not sim or not sim["sim_number"]:
                        return jsonify({"error": "Cette carte n’a pas de numéro de téléphone enregistré."}), 409
                    if equipment["sim_number"] and equipment["sim_number"] != sim["sim_number"]:
                        return jsonify({
                            "error": "Ce GPS a déjà une SIM. Retirez-la avant d’en associer une autre."
                        }), 409
                    if sim["status"] == "retired":
                        return jsonify({"error": "Cette SIM est hors service et ne peut pas être associée à un GPS."}), 409
                    if sim["status"] != "active" and sim["sim_number"] != equipment["sim_number"]:
                        return jsonify({"error": "Seules les SIM actives peuvent être associées à un GPS."}), 409
                    sim_number = sim["sim_number"]
                    assigned = conn.execute(
                        "SELECT id FROM equipments WHERE sim_number = ? AND id != ?",
                        (sim_number, equipment_id),
                    ).fetchone()
                    if assigned:
                        return jsonify({"error": "Cette SIM est déjà associée à un autre équipement."}), 409
            if sim_number and "sim_id" not in payload:
                was_registered = conn.execute(
                    "SELECT id FROM sim_cards WHERE sim_number = ?", (sim_number,)
                ).fetchone()
                conn.execute(
                    "INSERT OR IGNORE INTO sim_cards (sim_number, iccid, created_at, status) VALUES (?, NULL, ?, 'active')",
                    (sim_number, now_iso()),
                )
                if not was_registered:
                    created_sim = conn.execute(
                        "SELECT id FROM sim_cards WHERE sim_number = ?", (sim_number,)
                    ).fetchone()
                    record_sim_history(
                        conn,
                        "created",
                        sim_id=created_sim["id"],
                        sim_number=sim_number,
                        new_status="active",
                        details="Fiche créée lors de l’association au GPS",
                    )
            conn.execute(
                "UPDATE equipments SET sim_number = ? WHERE id = ?",
                (sim_number, equipment_id),
            )
            if previous_number != sim_number:
                previous_sim = conn.execute(
                    "SELECT id, iccid, status FROM sim_cards WHERE sim_number = ?",
                    (previous_number,),
                ).fetchone() if previous_number else None
                if previous_sim:
                    record_sim_history(
                        conn,
                        "gps_removed",
                        sim_id=previous_sim["id"],
                        sim_number=previous_number,
                        previous_sim_number=previous_number,
                        old_iccid=previous_sim["iccid"],
                        new_iccid=previous_sim["iccid"],
                        old_status=previous_sim["status"],
                        new_status=previous_sim["status"],
                        equipment_label=equipment["additional_number"],
                        equipment_imei=equipment["imei"],
                        details="SIM retirée du GPS",
                    )
                if sim_number:
                    current_sim = conn.execute(
                        "SELECT id, iccid, status FROM sim_cards WHERE sim_number = ?",
                        (sim_number,),
                    ).fetchone()
                    record_sim_history(
                        conn,
                        "gps_assigned",
                        sim_id=current_sim["id"] if current_sim else None,
                        sim_number=sim_number,
                        previous_sim_number=sim_number,
                        old_iccid=current_sim["iccid"] if current_sim else None,
                        new_iccid=current_sim["iccid"] if current_sim else None,
                        new_status=current_sim["status"] if current_sim else None,
                        equipment_label=equipment["additional_number"],
                        equipment_imei=equipment["imei"],
                        details="SIM associée au GPS",
                    )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Cette SIM est déjà associée à un autre équipement."}), 409
    return jsonify({"ok": True, "sim_number": sim_number or ""})


@app.post(f"{BASE_PATH}/equipment/sims/bulk")
def update_equipment_sims_bulk():
    payload = request.get_json(silent=True)
    assignments = payload.get("assignments") if isinstance(payload, dict) else None
    if (
        not isinstance(assignments, list)
        or not assignments
        or len(assignments) > 500
        or any(
            not isinstance(item, dict)
            or not isinstance(item.get("equipment_id"), int)
            or isinstance(item.get("equipment_id"), bool)
            or item["equipment_id"] < 1
            or not isinstance(item.get("sim_id"), int)
            or isinstance(item.get("sim_id"), bool)
            or item["sim_id"] < 1
            for item in assignments
        )
    ):
        return jsonify({"error": "Choisissez entre 1 et 500 associations GPS/SIM valides."}), 400
    equipment_ids = [item["equipment_id"] for item in assignments]
    sim_ids = [item["sim_id"] for item in assignments]
    if len(set(equipment_ids)) != len(equipment_ids) or len(set(sim_ids)) != len(sim_ids):
        return jsonify({"error": "Chaque GPS et chaque SIM ne peuvent apparaître qu’une fois dans le lot."}), 400

    try:
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            validated = []
            for assignment in assignments:
                equipment = conn.execute(
                    "SELECT id, sim_number, additional_number, imei FROM equipments WHERE id = ?",
                    (assignment["equipment_id"],),
                ).fetchone()
                sim = conn.execute(
                    "SELECT id, sim_number, iccid, status FROM sim_cards WHERE id = ?",
                    (assignment["sim_id"],),
                ).fetchone()
                if not equipment:
                    return jsonify({"error": f"GPS #{assignment['equipment_id']} introuvable. Aucune association n’a été modifiée."}), 404
                if not sim or not sim["sim_number"] or sim["status"] != "active":
                    return jsonify({"error": f"La SIM choisie pour {equipment['additional_number'] or equipment['imei']} n’est plus une ligne active disponible. Aucune association n’a été modifiée."}), 409
                if equipment["sim_number"] and equipment["sim_number"] != sim["sim_number"]:
                    return jsonify({"error": f"Le GPS {equipment['additional_number'] or equipment['imei']} a déjà une SIM. Retirez-la avant de la remplacer."}), 409
                if equipment["sim_number"] == sim["sim_number"]:
                    validated.append((equipment, sim, False))
                    continue
                assigned = conn.execute(
                    "SELECT additional_number, imei FROM equipments WHERE sim_number = ? AND id != ?",
                    (sim["sim_number"], equipment["id"]),
                ).fetchone()
                if assigned:
                    return jsonify({"error": f"La SIM choisie pour {equipment['additional_number'] or equipment['imei']} est déjà liée à {assigned['additional_number'] or assigned['imei']}. Aucune association n’a été modifiée."}), 409
                pending = conn.execute(
                    "SELECT 1 FROM sim_swap_requests WHERE status = 'pending' AND (sim_id = ? OR replacement_sim_id = ?)",
                    (sim["id"], sim["id"]),
                ).fetchone()
                if pending:
                    return jsonify({"error": f"La SIM choisie pour {equipment['additional_number'] or equipment['imei']} est réservée à un swap en attente. Aucune association n’a été modifiée."}), 409
                validated.append((equipment, sim, True))

            changed = 0
            for equipment, sim, needs_update in validated:
                if not needs_update:
                    continue
                conn.execute(
                    "UPDATE equipments SET sim_number = ? WHERE id = ?",
                    (sim["sim_number"], equipment["id"]),
                )
                record_sim_history(
                    conn,
                    "gps_assigned",
                    sim_id=sim["id"],
                    sim_number=sim["sim_number"],
                    previous_sim_number=sim["sim_number"],
                    old_iccid=sim["iccid"],
                    new_iccid=sim["iccid"],
                    old_status=sim["status"],
                    new_status=sim["status"],
                    equipment_label=equipment["additional_number"],
                    equipment_imei=equipment["imei"],
                    details="SIM associée au GPS par action groupée",
                )
                changed += 1
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Une SIM a été associée entre-temps. Aucune association de ce lot n’a été conservée."}), 409
    return jsonify({"ok": True, "updated": changed, "unchanged": len(assignments) - changed})


@app.get(f"{BASE_PATH}/sim")
def sim_cards():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT s.id, s.sim_number, s.iccid, s.created_at, s.status,
                   retired_event.previous_sim_number AS archived_sim_number,
                   retired_event.old_iccid AS archived_old_iccid,
                   retired_event.event_type AS retirement_event_type,
                   e.id AS equipment_id, e.imei, e.additional_number
            FROM sim_cards s
            LEFT JOIN equipments e ON e.sim_number = s.sim_number
            LEFT JOIN sim_history retired_event
              ON retired_event.id = (
                SELECT h.id
                FROM sim_history h
                WHERE h.sim_id = s.id AND h.new_status = 'retired'
                ORDER BY h.id DESC
                LIMIT 1
              )
            ORDER BY s.sim_number COLLATE NOCASE ASC
            """
        ).fetchall()
    return jsonify(
        {
            "items": [
                {
                    "id": row["id"],
                    "sim_number": row["sim_number"] or "",
                    "iccid": row["iccid"] or "",
                    "archived_sim_number": (
                        (row["sim_number"] or row["archived_sim_number"] or "")
                        if row["status"] == "retired" else ""
                    ),
                    "archived_iccid": (
                        (row["iccid"] or row["archived_old_iccid"] or "")
                        if row["status"] == "retired" else ""
                    ),
                    "retirement_event_type": row["retirement_event_type"] or "",
                    "created_at": row["created_at"],
                    "status": row["status"],
                    "status_label": {
                        "active": "Active",
                        "swappable": "Ligne à remplacer",
                        "blank": "Carte vierge",
                        "retired": "Hors service",
                    }.get(row["status"], row["status"]),
                    "equipment_id": row["equipment_id"],
                    "imei": row["imei"] or "",
                    "additional_number": row["additional_number"] or "",
                }
                for row in rows
            ],
            "count": len(rows),
        }
    )


def uploaded_iccid_csv():
    uploaded_file = request.files.get("file")
    if not uploaded_file or not uploaded_file.filename:
        raise ValueError("Choisissez un fichier CSV à analyser.")
    return read_iccid_csv(uploaded_file)


@app.post(f"{BASE_PATH}/sim/import-iccid/preview")
def preview_sim_iccid_import():
    try:
        records, invalid_rows = uploaded_iccid_csv()
        with get_db() as conn:
            plan = plan_iccid_import(conn, records, invalid_rows)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    return jsonify({
        "summary": plan["summary"],
        "candidates": plan["candidates"],
        "invalid_rows": plan["invalid_rows"],
    })


@app.post(f"{BASE_PATH}/sim/import-iccid/apply")
def apply_sim_iccid_import():
    try:
        records, invalid_rows = uploaded_iccid_csv()
        expected = json.loads(request.form.get("expected_candidates", ""))
    except (ValueError, json.JSONDecodeError) as error:
        return jsonify({"error": str(error) or "L’aperçu d’import est invalide. Analysez de nouveau le CSV."}), 400
    if (
        not isinstance(expected, list)
        or any(
            not isinstance(item, dict)
            or not isinstance(item.get("sim_id"), int)
            or isinstance(item.get("sim_id"), bool)
            or not isinstance(item.get("iccid"), str)
            for item in expected
        )
    ):
        return jsonify({"error": "L’aperçu d’import est invalide. Analysez de nouveau le CSV."}), 400

    try:
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            plan = plan_iccid_import(conn, records, invalid_rows)
            expected_pairs = sorted((item["sim_id"], item["iccid"]) for item in expected)
            candidate_pairs = sorted((item["sim_id"], item["iccid"]) for item in plan["candidates"])
            if expected_pairs != candidate_pairs:
                conn.rollback()
                return jsonify({"error": "Les SIM disponibles ont changé depuis l’aperçu. Analysez de nouveau le CSV avant de l’appliquer."}), 409

            for candidate in plan["candidates"]:
                cursor = conn.execute(
                    """
                    UPDATE sim_cards
                    SET iccid = ?
                    WHERE id = ? AND sim_number = ? AND COALESCE(iccid, '') = ''
                      AND status != 'retired'
                    """,
                    (candidate["iccid"], candidate["sim_id"], candidate["phone"]),
                )
                if cursor.rowcount != 1:
                    raise sqlite3.IntegrityError("Une SIM a changé pendant l’import.")
                sim = conn.execute(
                    """
                    SELECT s.status, e.additional_number, e.imei
                    FROM sim_cards s
                    LEFT JOIN equipments e ON e.sim_number = s.sim_number
                    WHERE s.id = ?
                    """,
                    (candidate["sim_id"],),
                ).fetchone()
                record_sim_history(
                    conn,
                    "updated",
                    sim_id=candidate["sim_id"],
                    sim_number=candidate["phone"],
                    previous_sim_number=candidate["phone"],
                    new_iccid=candidate["iccid"],
                    old_status=sim["status"],
                    new_status=sim["status"],
                    equipment_label=sim["additional_number"],
                    equipment_imei=sim["imei"],
                    details=f"ICCID complété depuis un CSV opérateur (ligne {candidate['line']})",
                )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Un ICCID existe déjà ou une SIM a changé. Aucun ICCID de cet import n’a été enregistré."}), 409

    return jsonify({
        "ok": True,
        "updated": len(plan["candidates"]),
        "summary": plan["summary"],
    })


@app.post(f"{BASE_PATH}/sim")
def create_sim_card():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Fournissez un ICCID ou un numéro de téléphone."}), 400
    sim_number = payload.get("sim_number", "")
    iccid = payload.get("iccid", "")
    if not isinstance(sim_number, str):
        return jsonify({"error": "Le numéro de téléphone doit être fourni sous forme de texte."}), 400
    if not isinstance(iccid, str):
        return jsonify({"error": "L'ICCID doit être fourni sous forme de texte."}), 400
    sim_number = sim_number.strip() or None
    iccid = iccid.strip() or None
    requested_status = payload.get("status")
    if requested_status is not None and (
        not isinstance(requested_status, str)
        or requested_status not in {"active", "swappable", "blank"}
    ):
        return jsonify({"error": "État de SIM invalide."}), 400
    if iccid and not iccid.isdigit():
        return jsonify({"error": "L'ICCID doit contenir uniquement des chiffres."}), 400
    if not sim_number and not iccid:
        return jsonify({"error": "Scannez un ICCID ou saisissez un numéro de téléphone."}), 400
    status = requested_status or ("blank" if not sim_number else "active")
    if status == "active" and not sim_number:
        return jsonify({"error": "Une SIM active doit avoir un numéro de téléphone."}), 400
    if status == "swappable" and not sim_number:
        return jsonify({"error": "Une ligne à remplacer doit avoir un numéro de téléphone."}), 400
    if status == "blank" and (sim_number or not iccid):
        return jsonify({"error": "Une carte vierge doit avoir un ICCID et aucun numéro attribué."}), 400
    try:
        with get_db() as conn:
            cursor = conn.execute(
                "INSERT INTO sim_cards (sim_number, iccid, created_at, status) VALUES (?, ?, ?, ?)",
                (sim_number, iccid, now_iso(), status),
            )
            record_sim_history(
                conn,
                "created",
                sim_id=cursor.lastrowid,
                sim_number=sim_number,
                new_iccid=iccid,
                new_status=status,
                details="SIM enregistrée",
            )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Ce numéro de SIM ou cet ICCID existe déjà."}), 409
    return jsonify({"ok": True, "id": cursor.lastrowid, "sim_number": sim_number or "", "iccid": iccid or ""}), 201


@app.post(f"{BASE_PATH}/sim/bulk")
def create_sim_cards_bulk():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("iccids"), str):
        return jsonify({"error": "Fournissez une liste d'ICCID."}), 400
    submitted_iccids = split_codes(payload["iccids"])
    if not submitted_iccids:
        return jsonify({"error": "Scannez ou collez au moins un ICCID."}), 400
    invalid = [iccid for iccid in submitted_iccids if not iccid.isdigit()]
    if invalid:
        return jsonify({"error": "Les ICCID doivent contenir uniquement des chiffres.", "invalid": invalid[:10]}), 400

    iccids = list(dict.fromkeys(submitted_iccids))
    stamp = now_iso()
    with get_db() as conn:
        created = 0
        for iccid in iccids:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO sim_cards (sim_number, iccid, created_at, status) VALUES (NULL, ?, ?, 'blank')",
                (iccid, stamp),
            )
            if cursor.rowcount:
                record_sim_history(
                    conn,
                    "created",
                    sim_id=cursor.lastrowid,
                    new_iccid=iccid,
                    new_status="blank",
                    details="Carte vierge ajoutée par scan en lot",
                )
            created += cursor.rowcount
        conn.commit()
    return jsonify(
        {
            "ok": True,
            "created": created,
            "duplicates": len(submitted_iccids) - created,
        }
    ), 201


@app.post(f"{BASE_PATH}/sim/bulk/status")
def update_sim_cards_bulk_status():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Fournissez les SIM et l’état à appliquer."}), 400
    sim_ids = payload.get("sim_ids")
    status = payload.get("status")
    if (
        not isinstance(sim_ids, list)
        or not sim_ids
        or len(sim_ids) > 500
        or any(not isinstance(sim_id, int) or isinstance(sim_id, bool) or sim_id < 1 for sim_id in sim_ids)
        or len(set(sim_ids)) != len(sim_ids)
    ):
        return jsonify({"error": "Sélectionnez entre 1 et 500 SIM différentes."}), 400
    if not isinstance(status, str) or status not in {"active", "swappable", "blank"}:
        return jsonify({"error": "État de SIM invalide."}), 400

    with get_db() as conn:
        placeholders = ",".join("?" for _ in sim_ids)
        rows = conn.execute(
            f"SELECT id, sim_number, iccid, status FROM sim_cards WHERE id IN ({placeholders})",
            sim_ids,
        ).fetchall()
        if len(rows) != len(sim_ids):
            return jsonify({"error": "Une ou plusieurs SIM sélectionnées sont introuvables."}), 404
        pending = conn.execute(
            f"""
            SELECT sim_id, replacement_sim_id FROM sim_swap_requests
            WHERE status = 'pending'
              AND (sim_id IN ({placeholders}) OR replacement_sim_id IN ({placeholders}))
            """,
            [*sim_ids, *sim_ids],
        ).fetchall()
        if pending:
            return jsonify({"error": "Une ou plusieurs SIM ont une demande opérateur en attente. Annulez-la ou confirmez-la d’abord."}), 409
        invalid = []
        for row in rows:
            if status in {"active", "swappable"} and not row["sim_number"]:
                invalid.append(row["id"])
            elif status == "blank" and (row["sim_number"] or not row["iccid"]):
                invalid.append(row["id"])
        if invalid:
            return jsonify({
                "error": "L’état choisi ne convient pas à toutes les SIM sélectionnées : un numéro est requis pour Active/À remplacer ; Carte vierge exige un ICCID et aucun numéro.",
                "invalid_ids": invalid,
            }), 409
        if any(row["status"] == "retired" for row in rows):
            return jsonify({"error": "Une SIM hors service ne peut pas être réactivée."}), 409
        conn.execute(
            f"UPDATE sim_cards SET status = ? WHERE id IN ({placeholders})",
            [status, *sim_ids],
        )
        for row in rows:
            if row["status"] != status:
                record_sim_history(
                    conn,
                    "status_changed",
                    sim_id=row["id"],
                    sim_number=row["sim_number"],
                    previous_sim_number=row["sim_number"],
                    old_iccid=row["iccid"],
                    new_iccid=row["iccid"],
                    old_status=row["status"],
                    new_status=status,
                    details="État modifié par action groupée",
                )
        conn.commit()
    return jsonify({"ok": True, "updated": len(sim_ids), "status": status})


@app.post(f"{BASE_PATH}/sim/bulk/delete")
def delete_sim_cards_bulk():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Fournissez les SIM à supprimer."}), 400
    sim_ids = payload.get("sim_ids")
    if (
        not isinstance(sim_ids, list)
        or not sim_ids
        or len(sim_ids) > 500
        or any(not isinstance(sim_id, int) or isinstance(sim_id, bool) or sim_id < 1 for sim_id in sim_ids)
        or len(set(sim_ids)) != len(sim_ids)
    ):
        return jsonify({"error": "Sélectionnez entre 1 et 500 SIM différentes."}), 400

    with get_db() as conn:
        placeholders = ",".join("?" for _ in sim_ids)
        rows = conn.execute(
            f"""
            SELECT s.id, s.sim_number, e.id AS equipment_id,
                   EXISTS(SELECT 1 FROM sim_history h WHERE h.sim_id = s.id) AS has_history
            FROM sim_cards s
            LEFT JOIN equipments e ON e.sim_number = s.sim_number
            WHERE s.id IN ({placeholders})
            """,
            sim_ids,
        ).fetchall()
        if len(rows) != len(sim_ids):
            return jsonify({"error": "Une ou plusieurs SIM sélectionnées sont introuvables."}), 404
        if any(row["equipment_id"] is not None for row in rows):
            return jsonify({"error": "Suppression refusée : retirez d’abord du GPS toute SIM sélectionnée qui est associée."}), 409
        if any(row["has_history"] for row in rows):
            return jsonify({"error": "Suppression refusée : une SIM sélectionnée a un historique. Déclarez-la hors service pour conserver sa trace."}), 409
        pending = conn.execute(
            f"""
            SELECT 1 FROM sim_swap_requests
            WHERE status = 'pending'
              AND (sim_id IN ({placeholders}) OR replacement_sim_id IN ({placeholders}))
            LIMIT 1
            """,
            [*sim_ids, *sim_ids],
        ).fetchone()
        if pending:
            return jsonify({"error": "Suppression refusée : une SIM sélectionnée est utilisée dans une demande opérateur en attente."}), 409
        conn.execute(f"DELETE FROM sim_cards WHERE id IN ({placeholders})", sim_ids)
        conn.commit()
    return jsonify({"ok": True, "deleted": len(sim_ids)})


@app.patch(f"{BASE_PATH}/sim/<int:sim_id>")
def update_sim_card(sim_id: int):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Fournissez le numéro et l'ICCID de la SIM."}), 400
    sim_number = payload.get("sim_number")
    iccid = payload.get("iccid", "")
    if not isinstance(sim_number, str):
        return jsonify({"error": "Le numéro de téléphone doit être fourni sous forme de texte."}), 400
    if not isinstance(iccid, str):
        return jsonify({"error": "L'ICCID doit être fourni sous forme de texte."}), 400
    sim_number = sim_number.strip() or None
    iccid = iccid.strip() or None
    requested_status = payload.get("status")
    if requested_status is not None and (
        not isinstance(requested_status, str)
        or requested_status not in {"active", "swappable", "blank", "retired"}
    ):
        return jsonify({"error": "État de SIM invalide."}), 400
    if iccid and not iccid.isdigit():
        return jsonify({"error": "L'ICCID doit contenir uniquement des chiffres."}), 400
    try:
        with get_db() as conn:
            existing = conn.execute(
                """
                SELECT s.sim_number, s.iccid, s.status,
                       e.id AS equipment_id, e.additional_number, e.imei
                FROM sim_cards s
                LEFT JOIN equipments e ON e.sim_number = s.sim_number
                WHERE s.id = ?
                """,
                (sim_id,),
            ).fetchone()
            if not existing:
                return jsonify({"error": "SIM introuvable."}), 404
            old_number = existing["sim_number"]
            old_iccid = existing["iccid"]
            old_status = existing["status"]
            if old_status == "retired":
                return jsonify({"error": "Cette SIM est hors service et son historique est conservé. Elle ne peut pas être modifiée."}), 409
            if not sim_number and not iccid:
                return jsonify({"error": "La SIM doit avoir un ICCID ou un numéro de téléphone."}), 400
            pending_swap = conn.execute(
                """
                SELECT 1 FROM sim_swap_requests
                WHERE status = 'pending' AND (sim_id = ? OR replacement_sim_id = ?)
                """,
                (sim_id, sim_id),
            ).fetchone()
            if pending_swap:
                return jsonify({"error": "Cette SIM participe à une demande opérateur en attente. Annulez-la avant de modifier la fiche."}), 409
            if old_number and old_iccid and iccid != old_iccid:
                return jsonify({
                    "error": "Pour changer l’ICCID d’une ligne, utilisez « Enregistrer le swap » avec une carte vierge. Le numéro et le GPS resteront inchangés."
                }), 409
            status = requested_status or ("blank" if not sim_number else "active")
            if status == "active" and not sim_number:
                return jsonify({"error": "Une SIM active doit avoir un numéro de téléphone."}), 400
            if status == "swappable" and not sim_number:
                return jsonify({"error": "Une ligne à remplacer doit avoir un numéro de téléphone."}), 400
            if status == "blank" and (sim_number or not iccid):
                return jsonify({"error": "Une carte vierge doit avoir un ICCID et aucun numéro attribué."}), 400
            if status in {"blank", "retired"} and existing["equipment_id"] is not None:
                return jsonify({"error": "Retirez d’abord cette SIM du GPS avant de la déclarer vierge ou hors service."}), 409
            if status == "retired":
                if sim_number != old_number or iccid != old_iccid:
                    return jsonify({"error": "La mise hors service conserve l’ICCID et le numéro dans le journal ; modifiez-les avant de retirer la SIM."}), 409
                sim_number = None
            conn.execute(
                "UPDATE sim_cards SET sim_number = ?, iccid = ?, status = ? WHERE id = ?",
                (sim_number, iccid, status, sim_id),
            )
            if sim_number != old_number:
                conn.execute(
                    "UPDATE equipments SET sim_number = ? WHERE sim_number = ?",
                    (sim_number, old_number),
                )
            if (sim_number, iccid, status) != (old_number, old_iccid, old_status):
                record_sim_history(
                    conn,
                    "retired" if status == "retired" else (
                        "status_changed" if status != old_status else "updated"
                    ),
                    sim_id=sim_id,
                    sim_number=sim_number,
                    previous_sim_number=old_number,
                    old_iccid=old_iccid,
                    new_iccid=iccid,
                    old_status=old_status,
                    new_status=status,
                    equipment_label=existing["additional_number"],
                    equipment_imei=existing["imei"],
                    details=(
                        f"SIM retirée du stock; ancien numéro : {old_number or 'non renseigné'}"
                        if status == "retired"
                        else "Fiche SIM modifiée"
                    ),
                )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Ce numéro de SIM ou cet ICCID existe déjà."}), 409
    return jsonify({"ok": True, "id": sim_id, "sim_number": sim_number, "iccid": iccid or ""})


@app.post(f"{BASE_PATH}/sim/bulk/update")
def update_sim_cards_bulk():
    payload = request.get_json(silent=True)
    updates = payload.get("updates") if isinstance(payload, dict) else None
    valid_statuses = {"active", "swappable", "blank"}
    if (
        not isinstance(updates, list)
        or not updates
        or len(updates) > 500
        or any(
            not isinstance(item, dict)
            or not isinstance(item.get("sim_id"), int)
            or isinstance(item.get("sim_id"), bool)
            or item["sim_id"] < 1
            or not isinstance(item.get("sim_number"), str)
            or not isinstance(item.get("iccid"), str)
            or not isinstance(item.get("status"), str)
            or item["status"] not in valid_statuses
            for item in updates
        )
    ):
        return jsonify({"error": "Fournissez entre 1 et 500 modifications SIM valides."}), 400
    sim_ids = [item["sim_id"] for item in updates]
    if len(set(sim_ids)) != len(sim_ids):
        return jsonify({"error": "Une SIM ne peut apparaître qu’une fois dans le lot."}), 400

    normalized_updates = [
        {
            "sim_id": item["sim_id"],
            "sim_number": item["sim_number"].strip() or None,
            "iccid": item["iccid"].strip() or None,
            "status": item["status"],
        }
        for item in updates
    ]
    proposed_numbers = [item["sim_number"] for item in normalized_updates if item["sim_number"]]
    proposed_iccids = [item["iccid"] for item in normalized_updates if item["iccid"]]
    if len(set(proposed_numbers)) != len(proposed_numbers):
        return jsonify({"error": "Les numéros proposés doivent être différents dans le lot."}), 400
    if len(set(proposed_iccids)) != len(proposed_iccids):
        return jsonify({"error": "Les ICCID proposés doivent être différents dans le lot."}), 400
    if any(not item["iccid"].isdigit() for item in normalized_updates if item["iccid"]):
        return jsonify({"error": "Les ICCID doivent contenir uniquement des chiffres."}), 400

    try:
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            validated = []
            for update in normalized_updates:
                existing = conn.execute(
                    """
                    SELECT s.sim_number, s.iccid, s.status,
                           e.id AS equipment_id, e.additional_number, e.imei
                    FROM sim_cards s
                    LEFT JOIN equipments e ON e.sim_number = s.sim_number
                    WHERE s.id = ?
                    """,
                    (update["sim_id"],),
                ).fetchone()
                if not existing:
                    return jsonify({"error": f"SIM #{update['sim_id']} introuvable. Aucune modification du lot n’a été enregistrée."}), 404
                if existing["status"] == "retired":
                    return jsonify({"error": "Une SIM sélectionnée est hors service et ne peut pas être modifiée. Aucune modification du lot n’a été enregistrée."}), 409
                if not update["sim_number"] and not update["iccid"]:
                    return jsonify({"error": "Chaque SIM doit conserver un ICCID ou un numéro. Aucune modification du lot n’a été enregistrée."}), 400
                if existing["sim_number"] and existing["iccid"] and update["iccid"] != existing["iccid"]:
                    return jsonify({"error": "L’ICCID d’une ligne déjà identifiée ne peut être modifié que par un swap. Aucune modification du lot n’a été enregistrée."}), 409
                if update["status"] in {"active", "swappable"} and not update["sim_number"]:
                    return jsonify({"error": "Une SIM active ou à remplacer doit avoir un numéro. Aucune modification du lot n’a été enregistrée."}), 400
                if update["status"] == "blank" and (update["sim_number"] or not update["iccid"]):
                    return jsonify({"error": "Une carte vierge doit avoir un ICCID et aucun numéro. Aucune modification du lot n’a été enregistrée."}), 400
                if update["status"] == "blank" and existing["equipment_id"] is not None:
                    return jsonify({"error": "Retirez d’abord du GPS toute SIM sélectionnée qui doit devenir vierge. Aucune modification du lot n’a été enregistrée."}), 409
                pending = conn.execute(
                    """
                    SELECT 1 FROM sim_swap_requests
                    WHERE status = 'pending' AND (sim_id = ? OR replacement_sim_id = ?)
                    """,
                    (update["sim_id"], update["sim_id"]),
                ).fetchone()
                if pending:
                    return jsonify({"error": "Une SIM sélectionnée participe à un swap en attente. Aucune modification du lot n’a été enregistrée."}), 409
                validated.append((update, existing))

            for update, existing in validated:
                if update["sim_number"]:
                    owner = conn.execute(
                        "SELECT id FROM sim_cards WHERE sim_number = ? AND id != ?",
                        (update["sim_number"], update["sim_id"]),
                    ).fetchone()
                    if owner:
                        return jsonify({"error": "Un numéro proposé appartient déjà à une autre SIM. Aucune modification du lot n’a été enregistrée."}), 409
                if update["iccid"]:
                    owner = conn.execute(
                        "SELECT id FROM sim_cards WHERE iccid = ? AND id != ?",
                        (update["iccid"], update["sim_id"]),
                    ).fetchone()
                    if owner:
                        return jsonify({"error": "Un ICCID proposé appartient déjà à une autre SIM. Aucune modification du lot n’a été enregistrée."}), 409

            changed = 0
            for update, existing in validated:
                old_number = existing["sim_number"]
                old_iccid = existing["iccid"]
                old_status = existing["status"]
                new_number = update["sim_number"]
                new_iccid = update["iccid"]
                new_status = update["status"]
                conn.execute(
                    "UPDATE sim_cards SET sim_number = ?, iccid = ?, status = ? WHERE id = ?",
                    (new_number, new_iccid, new_status, update["sim_id"]),
                )
                if new_number != old_number and old_number:
                    conn.execute(
                        "UPDATE equipments SET sim_number = ? WHERE sim_number = ?",
                        (new_number, old_number),
                    )
                if (new_number, new_iccid, new_status) != (old_number, old_iccid, old_status):
                    record_sim_history(
                        conn,
                        "status_changed" if new_status != old_status else "updated",
                        sim_id=update["sim_id"],
                        sim_number=new_number,
                        previous_sim_number=old_number,
                        old_iccid=old_iccid,
                        new_iccid=new_iccid,
                        old_status=old_status,
                        new_status=new_status,
                        equipment_label=existing["additional_number"],
                        equipment_imei=existing["imei"],
                        details="Fiche SIM modifiée par action groupée",
                    )
                    changed += 1
    except sqlite3.IntegrityError:
        return jsonify({"error": "Un numéro ou un ICCID a été pris entre-temps. Aucune modification du lot n’a été conservée."}), 409
    return jsonify({"ok": True, "updated": changed})


@app.post(f"{BASE_PATH}/sim/swaps/bulk")
def prepare_sim_swaps_bulk():
    payload = request.get_json(silent=True)
    swaps = payload.get("swaps") if isinstance(payload, dict) else None
    if (
        not isinstance(swaps, list)
        or not swaps
        or len(swaps) > 500
        or any(
            not isinstance(item, dict)
            or not isinstance(item.get("sim_id"), int)
            or isinstance(item.get("sim_id"), bool)
            or item["sim_id"] < 1
            or not isinstance(item.get("replacement_sim_id"), int)
            or isinstance(item.get("replacement_sim_id"), bool)
            or item["replacement_sim_id"] < 1
            for item in swaps
        )
    ):
        return jsonify({"error": "Choisissez entre 1 et 500 paires de remplacement valides."}), 400
    line_ids = [item["sim_id"] for item in swaps]
    replacement_ids = [item["replacement_sim_id"] for item in swaps]
    if (
        len(set(line_ids)) != len(line_ids)
        or len(set(replacement_ids)) != len(replacement_ids)
        or set(line_ids) & set(replacement_ids)
    ):
        return jsonify({"error": "Chaque ligne et chaque carte vierge ne peuvent être utilisées qu’une fois dans le lot."}), 400

    try:
        with get_db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            validated = []
            for swap in swaps:
                line = conn.execute(
                    "SELECT id, sim_number, iccid, status FROM sim_cards WHERE id = ?",
                    (swap["sim_id"],),
                ).fetchone()
                replacement = conn.execute(
                    "SELECT id, iccid, status FROM sim_cards WHERE id = ?",
                    (swap["replacement_sim_id"],),
                ).fetchone()
                if not line or not line["sim_number"]:
                    return jsonify({"error": "Une ligne à remplacer est introuvable. Aucune paire n’a été préparée."}), 404
                if line["status"] != "swappable":
                    return jsonify({"error": f"La ligne {line['sim_number']} n’est plus marquée « à remplacer ». Aucune paire n’a été préparée."}), 409
                if not replacement or replacement["status"] != "blank" or not replacement["iccid"]:
                    return jsonify({"error": f"La carte vierge choisie pour {line['sim_number']} n’est plus disponible. Aucune paire n’a été préparée."}), 409
                if conn.execute(
                    "SELECT 1 FROM sim_swap_requests WHERE status = 'pending' AND (sim_id = ? OR replacement_sim_id = ?)",
                    (line["id"], line["id"]),
                ).fetchone():
                    return jsonify({"error": f"La ligne {line['sim_number']} a déjà un swap en attente. Aucune paire n’a été préparée."}), 409
                if conn.execute(
                    "SELECT 1 FROM sim_swap_requests WHERE status = 'pending' AND (sim_id = ? OR replacement_sim_id = ?)",
                    (replacement["id"], replacement["id"]),
                ).fetchone():
                    return jsonify({"error": f"La carte vierge choisie pour {line['sim_number']} est déjà réservée. Aucune paire n’a été préparée."}), 409
                validated.append((line, replacement))

            stamp = now_iso()
            request_ids = []
            for line, replacement in validated:
                cursor = conn.execute(
                    """
                    INSERT INTO sim_swap_requests (
                        sim_id, replacement_sim_id, sim_number, old_iccid,
                        new_iccid, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (line["id"], replacement["id"], line["sim_number"], line["iccid"], replacement["iccid"], stamp),
                )
                request_ids.append(cursor.lastrowid)
                record_sim_history(
                    conn,
                    "swap_prepared",
                    sim_id=line["id"],
                    sim_number=line["sim_number"],
                    previous_sim_number=line["sim_number"],
                    old_iccid=line["iccid"],
                    new_iccid=line["iccid"],
                    old_status="swappable",
                    new_status="swappable",
                    details=f"Demande opérateur #{cursor.lastrowid} préparée avec la carte ICCID {replacement['iccid']}",
                    created_at=stamp,
                )
                record_sim_history(
                    conn,
                    "swap_prepared",
                    sim_id=replacement["id"],
                    old_iccid=replacement["iccid"],
                    new_iccid=replacement["iccid"],
                    old_status="blank",
                    new_status="blank",
                    details=f"Carte réservée pour la ligne {line['sim_number']} (demande #{cursor.lastrowid})",
                    created_at=stamp,
                )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Une ligne ou une carte a été réservée entre-temps. Aucune paire de ce lot n’a été conservée."}), 409
    return jsonify({"ok": True, "created": len(request_ids), "request_ids": request_ids})


@app.post(f"{BASE_PATH}/sim/<int:sim_id>/swap")
def swap_sim_card(sim_id: int):
    """Prepare a SIM replacement for operator approval without changing the active line."""
    payload = request.get_json(silent=True)
    replacement_id = payload.get("replacement_sim_id") if isinstance(payload, dict) else None
    if not isinstance(replacement_id, int) or isinstance(replacement_id, bool):
        return jsonify({"error": "Choisissez une carte vierge enregistrée."}), 400
    if replacement_id == sim_id:
        return jsonify({"error": "Choisissez une carte différente de la carte à remplacer."}), 400

    try:
        with get_db() as conn:
            line = conn.execute(
                "SELECT sim_number, iccid, status FROM sim_cards WHERE id = ?",
                (sim_id,),
            ).fetchone()
            replacement = conn.execute(
                "SELECT iccid, status FROM sim_cards WHERE id = ?",
                (replacement_id,),
            ).fetchone()
            if not line or not line["sim_number"]:
                return jsonify({"error": "La ligne à remplacer est introuvable."}), 404
            if line["status"] != "swappable":
                return jsonify({"error": "Cette ligne n’est pas marquée « à remplacer »."}), 409
            if not replacement or replacement["status"] != "blank" or not replacement["iccid"]:
                return jsonify({"error": "La carte choisie n’est plus vierge ou n’a pas d’ICCID."}), 409

            stamp = now_iso()
            cursor = conn.execute(
                """
                INSERT INTO sim_swap_requests (
                    sim_id, replacement_sim_id, sim_number, old_iccid,
                    new_iccid, status, created_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (sim_id, replacement_id, line["sim_number"], line["iccid"], replacement["iccid"], stamp),
            )
            record_sim_history(
                conn,
                "swap_prepared",
                sim_id=sim_id,
                sim_number=line["sim_number"],
                previous_sim_number=line["sim_number"],
                old_iccid=line["iccid"],
                new_iccid=line["iccid"],
                old_status="swappable",
                new_status="swappable",
                details=f"Demande opérateur #{cursor.lastrowid} préparée avec la carte ICCID {replacement['iccid']}",
                created_at=stamp,
            )
            record_sim_history(
                conn,
                "swap_prepared",
                sim_id=replacement_id,
                old_iccid=replacement["iccid"],
                new_iccid=replacement["iccid"],
                old_status="blank",
                new_status="blank",
                details=f"Carte réservée pour la ligne {line['sim_number']} (demande #{cursor.lastrowid})",
                created_at=stamp,
            )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "Cette ligne ou cette carte a déjà une demande opérateur en attente."}), 409
    return jsonify({
        "ok": True,
        "request_id": cursor.lastrowid,
        "sim_number": line["sim_number"],
        "old_iccid": line["iccid"] or "",
        "new_iccid": replacement["iccid"],
        "status": "pending",
    })


@app.get(f"{BASE_PATH}/sim/swap-requests")
def pending_sim_swap_requests():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, sim_id, replacement_sim_id, sim_number, old_iccid,
                   new_iccid, created_at
            FROM sim_swap_requests
            WHERE status = 'pending'
            ORDER BY id ASC
            """
        ).fetchall()
    return jsonify({"items": [dict(row) for row in rows], "count": len(rows)})


@app.post(f"{BASE_PATH}/sim/swap-requests/<int:request_id>/confirm")
def confirm_sim_swap_request(request_id: int):
    try:
        with get_db() as conn:
            request_row = conn.execute(
                """
                SELECT id, sim_id, replacement_sim_id, sim_number, old_iccid,
                       new_iccid, status
                FROM sim_swap_requests WHERE id = ?
                """,
                (request_id,),
            ).fetchone()
            if not request_row:
                return jsonify({"error": "Demande opérateur introuvable."}), 404
            if request_row["status"] != "pending":
                return jsonify({"error": "Cette demande n’est plus en attente."}), 409

            line = conn.execute(
                "SELECT id, sim_number, iccid, status FROM sim_cards WHERE id = ?",
                (request_row["sim_id"],),
            ).fetchone()
            replacement = conn.execute(
                "SELECT id, sim_number, iccid, status FROM sim_cards WHERE id = ?",
                (request_row["replacement_sim_id"],),
            ).fetchone()
            if (
                not line
                or line["sim_number"] != request_row["sim_number"]
                or line["status"] != "swappable"
            ):
                return jsonify({"error": "La ligne a changé depuis la préparation. Vérifiez-la avant de confirmer."}), 409
            if (
                not replacement
                or replacement["status"] != "blank"
                or replacement["iccid"] != request_row["new_iccid"]
            ):
                return jsonify({"error": "La carte vierge a changé depuis la préparation. Vérifiez-la avant de confirmer."}), 409

            stamp = now_iso()
            conn.execute(
                "INSERT INTO sim_swap_history (sim_number, old_iccid, new_iccid, created_at) VALUES (?, ?, ?, ?)",
                (line["sim_number"], line["iccid"], replacement["iccid"], stamp),
            )
            conn.execute(
                "UPDATE sim_cards SET sim_number = NULL, status = 'retired' WHERE id = ?",
                (request_row["sim_id"],),
            )
            conn.execute(
                "UPDATE sim_cards SET sim_number = ?, status = 'active' WHERE id = ?",
                (request_row["sim_number"], request_row["replacement_sim_id"]),
            )
            record_sim_history(
                conn,
                "swap_confirmed",
                sim_id=request_row["sim_id"],
                previous_sim_number=request_row["sim_number"],
                old_iccid=line["iccid"],
                new_iccid=line["iccid"],
                old_status="swappable",
                new_status="retired",
                details=f"Carte retirée après validation opérateur; ICCID remplacé par {replacement['iccid']}",
                created_at=stamp,
            )
            record_sim_history(
                conn,
                "swap_confirmed",
                sim_id=request_row["replacement_sim_id"],
                sim_number=request_row["sim_number"],
                old_iccid=replacement["iccid"],
                new_iccid=replacement["iccid"],
                old_status="blank",
                new_status="active",
                details=f"Carte activée après validation opérateur; ancienne carte ICCID {line['iccid'] or 'inconnu'}",
                created_at=stamp,
            )
            conn.execute(
                "UPDATE sim_swap_requests SET status = 'confirmed', completed_at = ? WHERE id = ?",
                (stamp, request_id),
            )
            conn.commit()
    except sqlite3.IntegrityError:
        return jsonify({"error": "La carte est déjà attribuée à une autre ligne."}), 409
    return jsonify({"ok": True, "sim_number": request_row["sim_number"], "iccid": request_row["new_iccid"]})


@app.delete(f"{BASE_PATH}/sim/swap-requests/<int:request_id>")
def cancel_sim_swap_request(request_id: int):
    with get_db() as conn:
        swap = conn.execute(
            """
            SELECT sim_id, replacement_sim_id, sim_number, old_iccid, new_iccid
            FROM sim_swap_requests WHERE id = ? AND status = 'pending'
            """,
            (request_id,),
        ).fetchone()
        if not swap:
            exists = conn.execute(
                "SELECT 1 FROM sim_swap_requests WHERE id = ?", (request_id,)
            ).fetchone()
            if not exists:
                return jsonify({"error": "Demande opérateur introuvable."}), 404
            return jsonify({"error": "Cette demande n’est plus en attente."}), 409
        stamp = now_iso()
        conn.execute(
            "UPDATE sim_swap_requests SET status = 'cancelled', completed_at = ? WHERE id = ?",
            (stamp, request_id),
        )
        record_sim_history(
            conn,
            "swap_cancelled",
            sim_id=swap["sim_id"],
            sim_number=swap["sim_number"],
            previous_sim_number=swap["sim_number"],
            old_iccid=swap["old_iccid"],
            new_iccid=swap["old_iccid"],
            old_status="swappable",
            new_status="swappable",
            details=f"Demande opérateur #{request_id} annulée",
            created_at=stamp,
        )
        record_sim_history(
            conn,
            "swap_cancelled",
            sim_id=swap["replacement_sim_id"],
            old_iccid=swap["new_iccid"],
            new_iccid=swap["new_iccid"],
            old_status="blank",
            new_status="blank",
            details=f"Carte libérée après annulation de la demande #{request_id}",
            created_at=stamp,
        )
        conn.commit()
    return jsonify({"ok": True})


@app.get(f"{BASE_PATH}/sim/swaps")
def sim_swap_history():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT id, sim_number, old_iccid, new_iccid, created_at
            FROM sim_swap_history
            ORDER BY id DESC
            LIMIT 100
            """
        ).fetchall()
    return jsonify({"items": [dict(row) for row in rows], "count": len(rows)})


@app.get(f"{BASE_PATH}/sim/<int:sim_id>/history")
def sim_card_history(sim_id: int):
    with get_db() as conn:
        sim = conn.execute(
            "SELECT id, sim_number, iccid FROM sim_cards WHERE id = ?", (sim_id,)
        ).fetchone()
        if not sim:
            return jsonify({"error": "SIM introuvable."}), 404
        rows = conn.execute(
            """
            SELECT id, event_type, sim_number, previous_sim_number,
                   old_iccid, new_iccid, old_status, new_status,
                   equipment_label, equipment_imei, details, actor, created_at
            FROM sim_history
            WHERE sim_id = ?
               OR (? != '' AND (sim_number = ? OR previous_sim_number = ?))
               OR (? != '' AND (old_iccid = ? OR new_iccid = ?))
            ORDER BY id DESC
            LIMIT 200
            """,
            (
                sim_id,
                sim["sim_number"] or "", sim["sim_number"] or "", sim["sim_number"] or "",
                sim["iccid"] or "", sim["iccid"] or "", sim["iccid"] or "",
            ),
        ).fetchall()
    return jsonify({"items": [dict(row) for row in rows], "count": len(rows)})


@app.delete(f"{BASE_PATH}/sim/<int:sim_id>")
def delete_sim_card(sim_id: int):
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT s.sim_number, s.status, e.id AS equipment_id,
                   EXISTS(SELECT 1 FROM sim_history h WHERE h.sim_id = s.id) AS has_history
            FROM sim_cards s
            LEFT JOIN equipments e ON e.sim_number = s.sim_number
            WHERE s.id = ?
            """,
            (sim_id,),
        ).fetchone()
        if not row:
            return jsonify({"error": "SIM introuvable."}), 404
        if row["equipment_id"] is not None:
            return jsonify({"error": "Cette SIM est associée à un équipement. Retirez-la de l'inventaire avant de la supprimer."}), 409
        if row["status"] == "retired" or row["has_history"]:
            return jsonify({"error": "Cette SIM a un historique. Déclarez-la hors service pour conserver sa trace au lieu de la supprimer."}), 409
        pending = conn.execute(
            """
            SELECT 1 FROM sim_swap_requests
            WHERE status = 'pending' AND (sim_id = ? OR replacement_sim_id = ?)
            """,
            (sim_id, sim_id),
        ).fetchone()
        if pending:
            return jsonify({"error": "Cette SIM est utilisée dans une demande opérateur en attente. Annulez-la avant de la supprimer."}), 409
        conn.execute("DELETE FROM sim_cards WHERE id = ?", (sim_id,))
        conn.commit()
    return jsonify({"ok": True})


@app.get(f"{BASE_PATH}/export.xlsx")
def export_xlsx():
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT e.additional_number, e.imei, COALESCE(e.sim_number, '') AS sim_number,
                   COALESCE(l.name, 'Sans lot') AS lot_name, e.model, e.note,
                   e.added_at, COALESCE(e.last_scan_at, '') AS last_scan_at
            FROM equipments e LEFT JOIN lots l ON l.id = e.lot_id
            ORDER BY e.imei ASC
            """
        ).fetchall()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Equipements"
    headers = ["Numéro additionnel", "IMEI", "SIM", "Lot", "Modèle", "Remarque", "Ajouté le", "Dernier scan"]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="173B5F")
    for row in rows:
        sheet.append([row[key] for key in ("additional_number", "imei", "sim_number", "lot_name", "model", "note", "added_at", "last_scan_at")])
    for column in sheet.columns:
        width = min(max(len(str(cell.value or "")) for cell in column) + 2, 42)
        sheet.column_dimensions[column[0].column_letter].width = width
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    filename = f"IMEI_Control_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return send_file(output, as_attachment=True, download_name=filename, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


init_db()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), debug=False)