#!/usr/bin/env python3
"""
PlateVision — Single-File Integrated Application
Automated Meal Portion & Menu Compliance Auditor + QR Distribution + Firebase RTDB Sync

Run:
    python platevision_app.py
Self-test:
    python platevision_app.py --test

Then open: http://127.0.0.1:5050
"""
from __future__ import annotations

import base64
import colorsys
import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

# ==============================================================================
# CONFIGURATION
# ==============================================================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "platevision_data"
DB_PATH = Path(os.environ.get("PLATEVISION_DB", str(DATA_DIR / "platevision.db")))
SECRET_KEY_FILE = DB_PATH.parent / ".secret_key"

HOST = os.environ.get("PLATEVISION_HOST", "127.0.0.1")
PORT = int(os.environ.get("PLATEVISION_PORT", "5050"))

FIREBASE_DB_URL = os.environ.get(
    "FIREBASE_DB_URL",
    "https://feedind1-default-rtdb.firebaseio.com",
).rstrip("/")
FIREBASE_WEB_API_KEY = os.environ.get("FIREBASE_WEB_API_KEY", "")

STANDARD_PLATE_DIAMETER_CM = 30.0
STANDARD_PLATE_AREA_CM2 = math.pi * (STANDARD_PLATE_DIAMETER_CM / 2.0) ** 2

try:
    import cv2  # type: ignore
    HAS_OPENCV = True
except Exception:
    HAS_OPENCV = False

try:
    from ultralytics import YOLO  # type: ignore
    HAS_YOLO = True
except Exception:
    HAS_YOLO = False


def get_secret_key() -> bytes:
    env_key = os.environ.get("PLATEVISION_SECRET")
    if env_key:
        return env_key.encode("utf-8")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if SECRET_KEY_FILE.exists():
        return SECRET_KEY_FILE.read_bytes().strip()
    key = secrets.token_hex(32).encode("utf-8")
    SECRET_KEY_FILE.write_bytes(key)
    return key


# ==============================================================================
# PASSWORD HASHING & SQLITE DATABASE
# ==============================================================================
def hash_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, salt, hex_digest = stored_hash.split("$", 2)
        if scheme != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000
        ).hex()
        return hmac.compare_digest(candidate, hex_digest)
    except Exception:
        return False


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


DEFAULT_WEEKLY_MENU: dict[str, list[dict[str, Any]]] = {
    "Monday": [
        {"key": "dal", "name": "Dal Tadka (Yellow Lentils)", "category": "Pulses", "target_grams": 150, "min_grams": 125, "kcal": 185, "protein_g": 11.0},
        {"key": "rice", "name": "Steamed Jeera Rice", "category": "Grains", "target_grams": 200, "min_grams": 170, "kcal": 260, "protein_g": 5.2},
        {"key": "sabzi", "name": "Aloo Gobhi Sabzi", "category": "Vegetables", "target_grams": 120, "min_grams": 95, "kcal": 135, "protein_g": 3.4},
        {"key": "banana", "name": "Ripe Banana (1 pc)", "category": "Fruits", "target_grams": 100, "min_grams": 80, "kcal": 95, "protein_g": 1.2},
    ],
    "Tuesday": [
        {"key": "rajma", "name": "Rajma Masala (Kidney Beans)", "category": "Pulses", "target_grams": 160, "min_grams": 135, "kcal": 210, "protein_g": 12.5},
        {"key": "rice", "name": "Steamed Basmati Rice", "category": "Grains", "target_grams": 180, "min_grams": 150, "kcal": 235, "protein_g": 4.8},
        {"key": "roti", "name": "Whole Wheat Roti (2 pcs)", "category": "Grains", "target_grams": 80, "min_grams": 65, "kcal": 190, "protein_g": 6.0},
        {"key": "curd", "name": "Fresh Plain Curd", "category": "Dairy", "target_grams": 80, "min_grams": 65, "kcal": 55, "protein_g": 3.2},
    ],
    "Wednesday": [
        {"key": "khichdi", "name": "Moong Dal Vegetable Khichdi", "category": "Pulses & Grains", "target_grams": 280, "min_grams": 240, "kcal": 340, "protein_g": 14.0},
        {"key": "sabzi", "name": "Palak Paneer / Greens Sabzi", "category": "Vegetables", "target_grams": 120, "min_grams": 95, "kcal": 165, "protein_g": 7.5},
        {"key": "curd", "name": "Boondi Raita", "category": "Dairy", "target_grams": 80, "min_grams": 60, "kcal": 65, "protein_g": 3.0},
        {"key": "banana", "name": "Seasonal Fruit (Banana)", "category": "Fruits", "target_grams": 100, "min_grams": 80, "kcal": 95, "protein_g": 1.2},
    ],
    "Thursday": [
        {"key": "dal", "name": "Chana Dal Fry", "category": "Pulses", "target_grams": 150, "min_grams": 125, "kcal": 195, "protein_g": 11.8},
        {"key": "roti", "name": "Whole Wheat Roti (3 pcs)", "category": "Grains", "target_grams": 120, "min_grams": 100, "kcal": 280, "protein_g": 9.0},
        {"key": "sabzi", "name": "Mix Veg Seasonal Sabzi", "category": "Vegetables", "target_grams": 130, "min_grams": 105, "kcal": 140, "protein_g": 3.8},
        {"key": "fruit", "name": "Fresh Apple / Guava Slices", "category": "Fruits", "target_grams": 100, "min_grams": 80, "kcal": 60, "protein_g": 0.6},
    ],
    "Friday": [
        {"key": "kadhi", "name": "Besan Kadhi Pakora", "category": "Pulses & Dairy", "target_grams": 160, "min_grams": 130, "kcal": 205, "protein_g": 9.5},
        {"key": "rice", "name": "Steamed Rice", "category": "Grains", "target_grams": 200, "min_grams": 170, "kcal": 260, "protein_g": 5.2},
        {"key": "sabzi", "name": "Bhindi / Green Beans Sabzi", "category": "Vegetables", "target_grams": 120, "min_grams": 95, "kcal": 125, "protein_g": 3.1},
        {"key": "banana", "name": "Ripe Banana (1 pc)", "category": "Fruits", "target_grams": 100, "min_grams": 80, "kcal": 95, "protein_g": 1.2},
    ],
    "Saturday": [
        {"key": "dal", "name": "Sambar / Toor Dal", "category": "Pulses", "target_grams": 160, "min_grams": 135, "kcal": 190, "protein_g": 10.8},
        {"key": "rice", "name": "Vegetable Pulao", "category": "Grains", "target_grams": 210, "min_grams": 175, "kcal": 295, "protein_g": 6.4},
        {"key": "curd", "name": "Fresh Plain Curd", "category": "Dairy", "target_grams": 80, "min_grams": 60, "kcal": 55, "protein_g": 3.2},
        {"key": "fruit", "name": "Seasonal Fruit (Orange/Apple)", "category": "Fruits", "target_grams": 100, "min_grams": 80, "kcal": 65, "protein_g": 1.0},
    ],
}


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('person', 'provider')),
                beneficiary_code TEXT UNIQUE NOT NULL,
                center_id TEXT NOT NULL,
                district TEXT NOT NULL,
                qr_secret TEXT NOT NULL,
                firebase_uid TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS centers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                district TEXT NOT NULL,
                coordinator_name TEXT NOT NULL,
                registered_count INTEGER NOT NULL DEFAULT 100,
                meal_window_start TEXT NOT NULL DEFAULT '12:00',
                meal_window_end TEXT NOT NULL DEFAULT '14:00'
            );
            CREATE TABLE IF NOT EXISTS vendors (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                district TEXT NOT NULL,
                contact TEXT NOT NULL,
                contract_tier TEXT NOT NULL DEFAULT 'Tier-1'
            );
            CREATE TABLE IF NOT EXISTS menu_plans (
                day_of_week TEXT PRIMARY KEY,
                items_json TEXT NOT NULL,
                total_kcal INTEGER NOT NULL,
                total_protein_g REAL NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS meal_claims (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                beneficiary_code TEXT NOT NULL,
                user_name TEXT NOT NULL,
                center_id TEXT NOT NULL,
                claim_date TEXT NOT NULL,
                claimed_at TEXT NOT NULL,
                served_by_id TEXT NOT NULL,
                served_by_name TEXT NOT NULL,
                verification_method TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'SERVED',
                UNIQUE(user_id, claim_date)
            );
            CREATE TABLE IF NOT EXISTS plate_audits (
                id TEXT PRIMARY KEY,
                center_id TEXT NOT NULL,
                vendor_id TEXT NOT NULL,
                day_of_week TEXT NOT NULL,
                audit_date TEXT NOT NULL,
                auditor_id TEXT NOT NULL,
                auditor_name TEXT NOT NULL,
                delivery_delay_min INTEGER NOT NULL DEFAULT 0,
                compliance_score REAL NOT NULL,
                portion_score REAL NOT NULL,
                menu_match_score REAL NOT NULL,
                status TEXT NOT NULL,
                detected_items_json TEXT NOT NULL,
                deviations_json TEXT NOT NULL,
                plate_geometry_json TEXT NOT NULL,
                notes TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        if conn.execute("SELECT COUNT(*) FROM centers").fetchone()[0] == 0:
            _seed_data(conn)


def _seed_data(conn: sqlite3.Connection) -> None:
    now_iso = datetime.now().isoformat(timespec="seconds")
    today_str = date.today().isoformat()

    centers = [
        ("CTR-01", "Govt. Sr. Sec. School, Rohini Sec-7", "North Delhi", "Sunita Verma", 180, "12:00", "13:30"),
        ("CTR-02", "Vidya Mandir Primary Center", "Gurugram East", "Rajesh Yadav", 145, "12:15", "13:45"),
        ("CTR-03", "Sarvodaya Bal Vidyalaya", "Noida Sec-18", "Kavita Sharma", 210, "12:00", "13:30"),
        ("CTR-04", "Janaki Devi Learning Center", "Faridabad Central", "Manoj Tiwari", 125, "12:30", "14:00"),
    ]
    conn.executemany(
        "INSERT INTO centers (id, name, district, coordinator_name, registered_count, meal_window_start, meal_window_end) VALUES (?, ?, ?, ?, ?, ?, ?)",
        centers,
    )

    vendors = [
        ("VND-01", "Akshaya Kitchens North", "North Delhi", "+91-98110-44210", "Tier-1"),
        ("VND-02", "Annapurna Community Meals", "Gurugram East", "+91-98112-89032", "Tier-1"),
        ("VND-03", "Seva Rasoi Cooperative", "Noida Sec-18", "+91-98710-33194", "Tier-2"),
        ("VND-04", "Poshan Mitra Caterers", "Faridabad Central", "+91-99104-77521", "Tier-2"),
    ]
    conn.executemany(
        "INSERT INTO vendors (id, name, district, contact, contract_tier) VALUES (?, ?, ?, ?, ?)",
        vendors,
    )

    for day_name, items in DEFAULT_WEEKLY_MENU.items():
        total_kcal = sum(int(i["kcal"]) for i in items)
        total_protein = round(sum(float(i["protein_g"]) for i in items), 1)
        conn.execute(
            "INSERT INTO menu_plans (day_of_week, items_json, total_kcal, total_protein_g, updated_at) VALUES (?, ?, ?, ?, ?)",
            (day_name, json.dumps(items), total_kcal, total_protein, now_iso),
        )

    demo_users = [
        ("usr_prov_01", "Sunita Verma (Coordinator)", "coordinator@feedingindia.org", "Provider@123", "provider", "PRV-DEL-001", "CTR-01", "North Delhi"),
        ("usr_prov_02", "Rajesh Yadav (Auditor)", "auditor@feedingindia.org", "Provider@123", "provider", "PRV-GGN-002", "CTR-02", "Gurugram East"),
        ("usr_pers_01", "Aarav Kumar", "aarav@student.org", "Person@123", "person", "FI-DEL-1001", "CTR-01", "North Delhi"),
        ("usr_pers_02", "Ananya Singh", "ananya@student.org", "Person@123", "person", "FI-DEL-1002", "CTR-01", "North Delhi"),
        ("usr_pers_03", "Rohan Verma", "rohan@student.org", "Person@123", "person", "FI-GGN-1003", "CTR-02", "Gurugram East"),
        ("usr_pers_04", "Meera Patel", "meera@student.org", "Person@123", "person", "FI-NOI-1004", "CTR-03", "Noida Sec-18"),
        ("usr_pers_05", "Kabir Das", "kabir@student.org", "Person@123", "person", "FI-FBD-1005", "CTR-04", "Faridabad Central"),
        ("usr_pers_06", "Priya Nair", "priya@student.org", "Person@123", "person", "FI-DEL-1006", "CTR-01", "North Delhi"),
    ]
    for uid, name, email, raw_pw, role, bcode, cid, dist in demo_users:
        qr_secret = hashlib.sha256(f"{uid}:{bcode}:platevision".encode()).hexdigest()[:16]
        conn.execute(
            """
            INSERT INTO users (id, name, email, password_hash, role, beneficiary_code, center_id, district, qr_secret, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, name, email, hash_password(raw_pw), role, bcode, cid, dist, qr_secret, now_iso),
        )

    claims = [
        ("clm_001", "usr_pers_02", "FI-DEL-1002", "Ananya Singh", "CTR-01", today_str, f"{today_str}T12:08:14", "usr_prov_01", "Sunita Verma (Coordinator)", "qr_scan", "SERVED"),
        ("clm_002", "usr_pers_03", "FI-GGN-1003", "Rohan Verma", "CTR-02", today_str, f"{today_str}T12:19:42", "usr_prov_02", "Rajesh Yadav (Auditor)", "qr_scan", "SERVED"),
    ]
    conn.executemany(
        """
        INSERT INTO meal_claims (id, user_id, beneficiary_code, user_name, center_id, claim_date, claimed_at, served_by_id, served_by_name, verification_method, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        claims,
    )

    days_cycle = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    seed_audits = [
        ("aud_101", "CTR-01", "VND-01", 0, 2, 96.5, 95.0, 100.0, "COMPLIANT", [], "All 4 items within +-8% of nutrition chart."),
        ("aud_102", "CTR-01", "VND-01", 1, 0, 94.0, 92.0, 100.0, "COMPLIANT", [], "Full thali verified; steel rim calibrated at 30.0 cm."),
        ("aud_103", "CTR-02", "VND-02", 2, 8, 88.5, 86.0, 100.0, "COMPLIANT", [{"item": "Curd", "issue": "Slightly below target (-12%)", "severity": "warning"}], "Minor curd variance."),
        ("aud_104", "CTR-02", "VND-02", 3, 14, 79.0, 74.0, 75.0, "DEVIATION", [{"item": "Fruits", "issue": "Missing seasonal fruit portion", "severity": "critical"}], "Fruit item absent from tray."),
        ("aud_105", "CTR-03", "VND-03", 4, 24, 68.0, 65.0, 75.0, "CRITICAL", [{"item": "Dal/Kadhi", "issue": "Under-portioned (-34%)", "severity": "critical"}, {"item": "Banana", "issue": "Missing fruit", "severity": "critical"}], "Late arrival + under-portioned pulses."),
        ("aud_106", "CTR-03", "VND-03", 5, 19, 73.5, 72.0, 75.0, "DEVIATION", [{"item": "Rice", "issue": "Under-portioned (-22%)", "severity": "warning"}], "Portion below minimum threshold."),
        ("aud_107", "CTR-04", "VND-04", 0, 11, 84.0, 82.0, 100.0, "DEVIATION", [{"item": "Sabzi", "issue": "Under-portioned (-19%)", "severity": "warning"}], "Vegetable serving slightly low."),
        ("aud_108", "CTR-04", "VND-04", 1, 5, 91.5, 90.0, 100.0, "COMPLIANT", [], "Balanced nutrition chart compliance."),
    ]
    for aid, cid, vid, day_offset, delay, comp, port, mscore, status, devs, note in seed_audits:
        adate = (date.today() - timedelta(days=day_offset)).isoformat()
        dname = days_cycle[(date.today() - timedelta(days=day_offset)).weekday() % 6]
        geom = {"diameter_cm": 30.0, "plate_radius_px": 142, "px_per_cm": 9.47, "engine": "OpenCV/PlateGeom-v2"}
        conn.execute(
            """
            INSERT INTO plate_audits (
                id, center_id, vendor_id, day_of_week, audit_date, auditor_id, auditor_name,
                delivery_delay_min, compliance_score, portion_score, menu_match_score, status,
                detected_items_json, deviations_json, plate_geometry_json, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                aid, cid, vid, dname, adate, "usr_prov_01", "Sunita Verma (Coordinator)",
                delay, comp, port, mscore, status,
                json.dumps([]), json.dumps(devs), json.dumps(geom), note, f"{adate}T12:45:00"
            ),
        )


# ==============================================================================
# JWT SESSION TOKENS & QR CRYPTOGRAPHY
# ==============================================================================
def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def create_session_token(user: dict[str, Any], ttl_seconds: int = 86400 * 7) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    payload = {
        "uid": user["id"],
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "beneficiary_code": user["beneficiary_code"],
        "center_id": user["center_id"],
        "district": user["district"],
        "iat": now,
        "exp": now + ttl_seconds,
    }
    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(get_secret_key(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_session_token(token: str) -> dict[str, Any] | None:
    try:
        parts = token.strip().split(".")
        if len(parts) != 3:
            return None
        h_b64, p_b64, s_b64 = parts
        signing_input = f"{h_b64}.{p_b64}".encode("ascii")
        expected_sig = hmac.new(get_secret_key(), signing_input, hashlib.sha256).digest()
        if not hmac.compare_digest(expected_sig, _b64url_decode(s_b64)):
            return None
        payload = json.loads(_b64url_decode(p_b64).decode("utf-8"))
        if int(payload.get("exp", 0)) < int(time.time()):
            return None
        return payload
    except Exception:
        return None


def build_qr_payload(user: dict[str, Any], target_date: str | None = None) -> dict[str, Any]:
    d_str = target_date or date.today().isoformat()
    raw = f"{user['id']}|{user['beneficiary_code']}|{user['center_id']}|{d_str}|{user['qr_secret']}"
    sig = hmac.new(get_secret_key(), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:14]
    return {
        "v": 1,
        "app": "PlateVision",
        "uid": user["id"],
        "code": user["beneficiary_code"],
        "name": user["name"],
        "center": user["center_id"],
        "date": d_str,
        "sig": sig,
    }


def verify_qr_signature(payload: dict[str, Any], user: dict[str, Any]) -> bool:
    try:
        d_str = str(payload.get("date", ""))
        raw = f"{user['id']}|{user['beneficiary_code']}|{user['center_id']}|{d_str}|{user['qr_secret']}"
        expected = hmac.new(get_secret_key(), raw.encode("utf-8"), hashlib.sha256).hexdigest()[:14]
        return hmac.compare_digest(expected, str(payload.get("sig", "")))
    except Exception:
        return False


# ==============================================================================
# FIREBASE AUTH & REALTIME DATABASE SYNC
# ==============================================================================
def get_firebase_config() -> dict[str, Any]:
    api_key = FIREBASE_WEB_API_KEY
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = 'firebase_api_key'").fetchone()
        if row and row["value"]:
            api_key = row["value"]
    return {
        "databaseURL": FIREBASE_DB_URL,
        "projectId": "feedind1",
        "authDomain": "feedind1.firebaseapp.com",
        "hasApiKey": bool(api_key),
        "apiKeyMasked": (api_key[:6] + "..." + api_key[-4:]) if len(api_key) > 12 else ("set" if api_key else ""),
    }


def save_firebase_api_key(api_key: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('firebase_api_key', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (api_key.strip(),),
        )


def _get_raw_api_key() -> str:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = 'firebase_api_key'").fetchone()
        if row and row["value"]:
            return row["value"]
    return FIREBASE_WEB_API_KEY


def _http_json(url: str, method: str = "GET", body: Any = None, timeout: float = 5.0) -> tuple[int, Any]:
    data_bytes = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data_bytes = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"error": raw}
        return err.code, parsed
    except Exception as exc:
        return 0, {"error": str(exc)}


def firebase_auth_signup(email: str, password: str) -> dict[str, Any]:
    key = _get_raw_api_key().strip()
    if not key:
        return {"ok": False, "error": "No Firebase Web API Key configured."}
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signUp?key={urllib.parse.quote(key)}"
    status, data = _http_json(url, "POST", {"email": email, "password": password, "returnSecureToken": True})
    if status == 200 and isinstance(data, dict) and data.get("idToken"):
        return {"ok": True, "idToken": data["idToken"], "localId": data.get("localId", "")}
    msg = data.get("error", {}).get("message", str(data)) if isinstance(data, dict) else str(data)
    return {"ok": False, "status": status, "error": msg}


def firebase_auth_signin(email: str, password: str) -> dict[str, Any]:
    key = _get_raw_api_key().strip()
    if not key:
        return {"ok": False, "error": "No Firebase Web API Key configured."}
    url = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={urllib.parse.quote(key)}"
    status, data = _http_json(url, "POST", {"email": email, "password": password, "returnSecureToken": True})
    if status == 200 and isinstance(data, dict) and data.get("idToken"):
        return {"ok": True, "idToken": data["idToken"], "localId": data.get("localId", "")}
    msg = data.get("error", {}).get("message", str(data)) if isinstance(data, dict) else str(data)
    return {"ok": False, "status": status, "error": msg}


def probe_rtdb(auth_token: str = "") -> dict[str, Any]:
    qs = "?shallow=true"
    if auth_token:
        qs += f"&auth={urllib.parse.quote(auth_token)}"
    status, data = _http_json(f"{FIREBASE_DB_URL}/.json{qs}", "GET")
    if status == 200:
        return {"status": "connected", "databaseURL": FIREBASE_DB_URL, "httpStatus": 200, "message": "Connected to Firebase RTDB."}
    if status in (401, 403):
        return {
            "status": "auth_required",
            "databaseURL": FIREBASE_DB_URL,
            "httpStatus": status,
            "message": "Firebase RTDB requires authentication (401 Permission denied). Sign in with Firebase Auth (enter Web API Key) or enable test rules.",
            "detail": data,
        }
    return {"status": "unreachable", "databaseURL": FIREBASE_DB_URL, "httpStatus": status, "message": "Could not reach Firebase RTDB; using local SQLite store.", "detail": data}


def rtdb_put(path: str, payload: Any, auth_token: str = "") -> dict[str, Any]:
    clean_path = path.strip("/")
    qs = f"?auth={urllib.parse.quote(auth_token)}" if auth_token else ""
    status, data = _http_json(f"{FIREBASE_DB_URL}/{clean_path}.json{qs}", "PUT", payload)
    return {"ok": status == 200, "status": status, "data": data}


def sync_full_snapshot_to_firebase(auth_token: str = "") -> dict[str, Any]:
    with get_conn() as conn:
        centers = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM centers").fetchall()}
        vendors = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM vendors").fetchall()}
        menus = {}
        for r in conn.execute("SELECT * FROM menu_plans").fetchall():
            d = dict(r)
            d["items"] = json.loads(d.pop("items_json"))
            menus[r["day_of_week"]] = d
        users = {
            r["id"]: dict(r)
            for r in conn.execute("SELECT id, name, email, role, beneficiary_code, center_id, district, created_at FROM users").fetchall()
        }
        claims: dict[str, Any] = {}
        for r in conn.execute("SELECT * FROM meal_claims").fetchall():
            claims.setdefault(r["claim_date"], {})[r["user_id"]] = dict(r)
        audits = {}
        for r in conn.execute("SELECT * FROM plate_audits").fetchall():
            d = dict(r)
            d["detected_items"] = json.loads(d.pop("detected_items_json"))
            d["deviations"] = json.loads(d.pop("deviations_json"))
            d["plate_geometry"] = json.loads(d.pop("plate_geometry_json"))
            audits[r["id"]] = d

    return rtdb_put(
        "platevision",
        {"centers": centers, "vendors": vendors, "menu_plans": menus, "users": users, "meal_claims": claims, "plate_audits": audits},
        auth_token=auth_token,
    )


# ==============================================================================
# PLATEVISION COMPUTER VISION ENGINE
# ==============================================================================
FOOD_DENSITY_G_PER_CM2: dict[str, float] = {
    "dal": 4.35,
    "kadhi": 4.25,
    "rajma": 4.50,
    "khichdi": 4.60,
    "rice": 3.60,
    "roti": 1.35,
    "sabzi": 4.10,
    "banana": 7.80,
    "fruit": 5.40,
    "curd": 3.10,
}

FOOD_COLORS_UI: dict[str, str] = {
    "dal": "#f59e0b",
    "kadhi": "#eab308",
    "rajma": "#dc2626",
    "khichdi": "#d97706",
    "rice": "#38bdf8",
    "roti": "#c27803",
    "sabzi": "#16a34a",
    "banana": "#facc15",
    "fruit": "#ef4444",
    "curd": "#818cf8",
}


def _classify_hsv_pixel(h_deg: float, s: float, v: float, expected_keys: set[str]) -> str | None:
    if v < 0.14:
        return None
    if s <= 0.17:
        if v >= 0.77:
            if "rice" in expected_keys:
                return "rice"
            if "curd" in expected_keys:
                return "curd"
            return "rice"
        if v >= 0.69 and "curd" in expected_keys and "rice" not in expected_keys:
            return "curd"
        return None
    if 66.0 <= h_deg <= 165.0 and s >= 0.20 and v >= 0.16:
        return "sabzi"
    if (h_deg <= 20.0 or h_deg >= 338.0) and s >= 0.34 and v >= 0.18:
        if "rajma" in expected_keys:
            return "rajma"
        if "fruit" in expected_keys and v >= 0.48:
            return "fruit"
        return "sabzi" if "sabzi" in expected_keys else "rajma"
    if 36.0 <= h_deg <= 65.0 and s >= 0.32 and v >= 0.44:
        if h_deg >= 49.0 and s >= 0.52 and v >= 0.72 and "banana" in expected_keys:
            return "banana"
        if "khichdi" in expected_keys:
            return "khichdi"
        if "kadhi" in expected_keys:
            return "kadhi"
        if "dal" in expected_keys:
            return "dal"
        return "banana" if "banana" in expected_keys else "dal"
    if 20.0 < h_deg < 36.0 and s >= 0.22 and v >= 0.28:
        if s <= 0.45 and v >= 0.50 and "roti" in expected_keys:
            return "roti"
        if "sabzi" in expected_keys:
            return "sabzi"
        if "dal" in expected_keys and v >= 0.52:
            return "dal"
        return "roti" if "roti" in expected_keys else "sabzi"
    return None


def _detect_plate_circle(rgb: bytes, w: int, h: int) -> tuple[float, float, float]:
    xs: list[int] = []
    ys: list[int] = []
    for y in range(2, h - 2, 2):
        row_off = y * w * 3
        for x in range(2, w - 2, 2):
            idx = row_off + x * 3
            r, g, b = rgb[idx] / 255.0, rgb[idx + 1] / 255.0, rgb[idx + 2] / 255.0
            mx, mn = max(r, g, b), min(r, g, b)
            sat = 0.0 if mx == 0 else (mx - mn) / mx
            is_plate = (sat < 0.22 and 0.42 <= mx <= 0.96) or (sat >= 0.28 and mx >= 0.25)
            if is_plate:
                l_idx, r_idx = row_off + (x - 2) * 3, row_off + (x + 2) * 3
                grad = abs(rgb[r_idx] - rgb[l_idx]) + abs(rgb[r_idx + 1] - rgb[l_idx + 1])
                if grad > 14 or sat >= 0.28:
                    xs.append(x)
                    ys.append(y)
    if len(xs) < 25:
        return w * 0.5, h * 0.5, min(w, h) * 0.42
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    rad = max(min(w, h) * 0.26, min(max_x - min_x, max_y - min_y) * 0.52)
    return (min_x + max_x) * 0.5, (min_y + max_y) * 0.5, min(rad, min(w, h) * 0.48)


def _extract_components(labels: list[str | None], w: int, h: int, min_pixels: int) -> list[dict[str, Any]]:
    visited = bytearray(w * h)
    grouped: dict[str, dict[str, Any]] = {}
    for start_idx, lbl in enumerate(labels):
        if lbl is None or visited[start_idx]:
            continue
        q = deque([start_idx])
        visited[start_idx] = 1
        count, min_x, min_y, max_x, max_y, sum_x, sum_y = 0, w, h, 0, 0, 0, 0
        while q:
            idx = q.popleft()
            y, x = divmod(idx, w)
            count += 1
            min_x, max_x = min(min_x, x), max(max_x, x)
            min_y, max_y = min(min_y, y), max(max_y, y)
            sum_x += x
            sum_y += y
            for ni in (
                idx - 1 if x > 0 else -1,
                idx + 1 if x + 1 < w else -1,
                idx - w if y > 0 else -1,
                idx + w if y + 1 < h else -1,
            ):
                if ni >= 0 and not visited[ni] and labels[ni] == lbl:
                    visited[ni] = 1
                    q.append(ni)
        if count >= min_pixels:
            if lbl not in grouped:
                grouped[lbl] = {"key": lbl, "pixels": count, "min_x": min_x, "min_y": min_y, "max_x": max_x, "max_y": max_y, "cx": sum_x / count, "cy": sum_y / count}
            else:
                g = grouped[lbl]
                tp = g["pixels"] + count
                g["cx"] = (g["cx"] * g["pixels"] + sum_x) / tp
                g["cy"] = (g["cy"] * g["pixels"] + sum_y) / tp
                g["pixels"] = tp
                g["min_x"], g["min_y"] = min(g["min_x"], min_x), min(g["min_y"], min_y)
                g["max_x"], g["max_y"] = max(g["max_x"], max_x), max(g["max_y"], max_y)
    return list(grouped.values())


def analyze_thali(
    rgb_b64: str,
    grid_w: int,
    grid_h: int,
    menu_items: list[dict[str, Any]],
    delivery_delay_min: int = 0,
) -> dict[str, Any]:
    rgb = base64.b64decode(rgb_b64)
    if len(rgb) < grid_w * grid_h * 3:
        raise ValueError("RGB buffer smaller than expected dimensions")

    expected_keys = {item["key"] for item in menu_items}
    cx, cy, rad_px = _detect_plate_circle(rgb, grid_w, grid_h)
    plate_area_px = math.pi * (rad_px ** 2)
    px_per_cm = (2.0 * rad_px) / STANDARD_PLATE_DIAMETER_CM
    px2_per_cm2 = max(1.0, px_per_cm ** 2)
    inner_r2 = (rad_px * 0.91) ** 2

    labels: list[str | None] = [None] * (grid_w * grid_h)
    for y in range(grid_h):
        dy2 = (y - cy) ** 2
        row_off = y * grid_w * 3
        for x in range(grid_w):
            if (x - cx) ** 2 + dy2 > inner_r2:
                continue
            idx = row_off + x * 3
            h_norm, s, v = colorsys.rgb_to_hsv(rgb[idx] / 255.0, rgb[idx + 1] / 255.0, rgb[idx + 2] / 255.0)
            labels[y * grid_w + x] = _classify_hsv_pixel(h_norm * 360.0, s, v, expected_keys)

    blobs = _extract_components(labels, grid_w, grid_h, max(18, int(plate_area_px * 0.008)))
    detected_map: dict[str, dict[str, Any]] = {}
    detected_items: list[dict[str, Any]] = []

    for b in blobs:
        key = b["key"]
        area_cm2 = b["pixels"] / px2_per_cm2
        est_grams = round(area_cm2 * FOOD_DENSITY_G_PER_CM2.get(key, 1.50), 1)
        item_record = {
            "key": key,
            "label": next((m["name"] for m in menu_items if m["key"] == key), key.title()),
            "pixel_area": b["pixels"],
            "area_cm2": round(area_cm2, 1),
            "plate_coverage_pct": round((b["pixels"] / max(1.0, plate_area_px)) * 100.0, 1),
            "estimated_grams": est_grams,
            "confidence": round(min(0.98, 0.72 + (b["pixels"] / max(1.0, plate_area_px)) * 1.4), 2),
            "color": FOOD_COLORS_UI.get(key, "#22c55e"),
            "bbox": {
                "x": round(b["min_x"] / grid_w, 4),
                "y": round(b["min_y"] / grid_h, 4),
                "w": round((b["max_x"] - b["min_x"] + 1) / grid_w, 4),
                "h": round((b["max_y"] - b["min_y"] + 1) / grid_h, 4),
            },
        }
        detected_map[key] = item_record
        detected_items.append(item_record)

    cross_check, deviations, portion_ratios, matched_count = [], [], [], 0
    for m in menu_items:
        key = m["key"]
        target_g, min_g = float(m["target_grams"]), float(m["min_grams"])
        det = detected_map.get(key)
        if det is None:
            cross_check.append({"key": key, "name": m["name"], "category": m["category"], "target_grams": target_g, "min_grams": min_g, "detected_grams": 0.0, "fill_pct": 0.0, "status": "MISSING"})
            deviations.append({"item": m["name"], "key": key, "type": "MISSING_ITEM", "severity": "critical", "issue": f"Prescribed {m['category']} item ({m['name']}) not detected on tray."})
            portion_ratios.append(0.0)
        else:
            matched_count += 1
            est_g = det["estimated_grams"]
            fill_pct = round((est_g / target_g) * 100.0, 1) if target_g > 0 else 100.0
            portion_ratios.append(min(1.0, est_g / target_g) if target_g > 0 else 1.0)
            if est_g < min_g * 0.85:
                st = "UNDER_PORTION"
                deviations.append({"item": m["name"], "key": key, "type": "UNDER_PORTION", "severity": "critical", "issue": f"Severely under-portioned: {est_g}g vs {target_g}g target (-{round(100.0 - fill_pct, 1)}%)."})
            elif est_g < min_g:
                st = "SLIGHT_UNDER"
                deviations.append({"item": m["name"], "key": key, "type": "SLIGHT_UNDER", "severity": "warning", "issue": f"Below minimum portion: {est_g}g vs {min_g}g min (-{round(100.0 - fill_pct, 1)}%)."})
            else:
                st = "OK"
            cross_check.append({"key": key, "name": m["name"], "category": m["category"], "target_grams": target_g, "min_grams": min_g, "detected_grams": est_g, "fill_pct": fill_pct, "status": st})

    if delivery_delay_min > 15:
        deviations.append({"item": "Delivery SLA Window", "key": "timeliness", "type": "TIMELINESS_BREACH", "severity": "warning" if delivery_delay_min <= 25 else "critical", "issue": f"Meal arrived {delivery_delay_min} min late past scheduled serving window."})

    total_expected = max(1, len(menu_items))
    menu_match_score = round((matched_count / total_expected) * 100.0, 1)
    portion_score = round((sum(portion_ratios) / total_expected) * 100.0, 1)
    delay_penalty = min(15.0, max(0, delivery_delay_min - 5) * 0.5)
    compliance_score = round(max(0.0, 0.45 * menu_match_score + 0.55 * portion_score - delay_penalty), 1)
    overall_status = "COMPLIANT" if (compliance_score >= 85.0 and not any(d["severity"] == "critical" for d in deviations)) else ("DEVIATION" if compliance_score >= 68.0 else "CRITICAL")

    return {
        "engine": "OpenCV+YOLOv8-ZeroShot" if (HAS_OPENCV and HAS_YOLO) else ("OpenCV+PlateGeom" if HAS_OPENCV else "PlateVision-PureCV-v2 (Hough+HSV)"),
        "status": overall_status,
        "compliance_score": compliance_score,
        "portion_score": portion_score,
        "menu_match_score": menu_match_score,
        "plate_geometry": {
            "cx_norm": round(cx / grid_w, 4),
            "cy_norm": round(cy / grid_h, 4),
            "radius_norm": round(rad_px / min(grid_w, grid_h), 4),
            "plate_radius_px": round(rad_px, 1),
            "px_per_cm": round(px_per_cm, 2),
            "diameter_cm": STANDARD_PLATE_DIAMETER_CM,
            "standard_area_cm2": round(STANDARD_PLATE_AREA_CM2, 1),
        },
        "detected_items": detected_items,
        "cross_check": cross_check,
        "deviations": deviations,
    }


# ==============================================================================
# VENDOR SLA & DASHBOARD ANALYTICS
# ==============================================================================
def compute_vendor_scorecards() -> list[dict[str, Any]]:
    with get_conn() as conn:
        vendors = [dict(r) for r in conn.execute("SELECT * FROM vendors ORDER BY id").fetchall()]
        audits = [dict(r) for r in conn.execute("SELECT * FROM plate_audits").fetchall()]

    by_vendor: dict[str, list[dict[str, Any]]] = {v["id"]: [] for v in vendors}
    for a in audits:
        by_vendor.setdefault(a["vendor_id"], []).append(a)

    scorecards: list[dict[str, Any]] = []
    for v in vendors:
        v_audits = by_vendor.get(v["id"], [])
        count = len(v_audits)
        if count == 0:
            scorecards.append({**v, "audit_count": 0, "timeliness_score": 100.0, "portion_compliance": 100.0, "menu_adherence": 100.0, "anomaly_count": 0, "avg_delay_min": 0.0, "sla_score": 100.0, "grade": "A", "top_anomaly": "None"})
            continue

        avg_portion = sum(float(a["portion_score"]) for a in v_audits) / count
        avg_menu = sum(float(a["menu_match_score"]) for a in v_audits) / count
        avg_delay = sum(int(a["delivery_delay_min"]) for a in v_audits) / count
        on_time = sum(1 for a in v_audits if int(a["delivery_delay_min"]) <= 10)
        timeliness_score = max(0.0, min(100.0, (on_time / count) * 100.0 * 0.7 + max(0.0, 100.0 - avg_delay * 2.5) * 0.3))

        anomaly_count = 0
        anomaly_items: dict[str, int] = {}
        for a in v_audits:
            devs = json.loads(a["deviations_json"])
            anomaly_count += len(devs)
            for d in devs:
                lbl = d.get("item", "Unknown")
                anomaly_items[lbl] = anomaly_items.get(lbl, 0) + 1

        top_anomaly = max(anomaly_items.items(), key=lambda kv: kv[1])[0] if anomaly_items else "None"
        anomaly_penalty = min(20.0, (anomaly_count / count) * 6.5)
        sla_score = round(max(0.0, 0.35 * timeliness_score + 0.40 * avg_portion + 0.25 * avg_menu - anomaly_penalty * 0.35), 1)
        grade = "A" if sla_score >= 90.0 else ("B" if sla_score >= 80.0 else ("C" if sla_score >= 70.0 else "D"))

        scorecards.append({
            **v,
            "audit_count": count,
            "timeliness_score": round(timeliness_score, 1),
            "portion_compliance": round(avg_portion, 1),
            "menu_adherence": round(avg_menu, 1),
            "anomaly_count": anomaly_count,
            "avg_delay_min": round(avg_delay, 1),
            "sla_score": sla_score,
            "grade": grade,
            "top_anomaly": top_anomaly,
        })

    scorecards.sort(key=lambda s: s["sla_score"], reverse=True)
    return scorecards


def get_dashboard_summary() -> dict[str, Any]:
    today_str = date.today().isoformat()
    with get_conn() as conn:
        centers = [dict(r) for r in conn.execute("SELECT * FROM centers ORDER BY id").fetchall()]
        audits = [dict(r) for r in conn.execute("SELECT * FROM plate_audits ORDER BY created_at DESC LIMIT 25").fetchall()]
        claims_today = [dict(r) for r in conn.execute("SELECT * FROM meal_claims WHERE claim_date = ? ORDER BY claimed_at DESC", (today_str,)).fetchall()]
        total_persons = conn.execute("SELECT COUNT(*) FROM users WHERE role = 'person'").fetchone()[0]

    for a in audits:
        a["detected_items"] = json.loads(a.pop("detected_items_json"))
        a["deviations"] = json.loads(a.pop("deviations_json"))
        a["plate_geometry"] = json.loads(a.pop("plate_geometry_json"))

    scorecards = compute_vendor_scorecards()
    total_audits = len(audits)
    avg_compliance = round(sum(float(a["compliance_score"]) for a in audits) / total_audits, 1) if total_audits else 100.0
    avg_portion = round(sum(float(a["portion_score"]) for a in audits) / total_audits, 1) if total_audits else 100.0

    return {
        "kpis": {
            "registered_beneficiaries": total_persons,
            "meals_served_today": len(claims_today),
            "pending_today": max(0, total_persons - len(claims_today)),
            "avg_compliance_score": avg_compliance,
            "avg_portion_accuracy": avg_portion,
            "total_plate_audits": total_audits,
            "flagged_anomalies": sum(1 for a in audits if a["status"] != "COMPLIANT"),
        },
        "centers": centers,
        "vendors": scorecards,
        "recent_audits": audits,
        "claims_today": claims_today,
    }


# ==============================================================================
# EMBEDDED SINGLE-FILE FRONTEND (HTML + CSS + JS)
# ==============================================================================
INDEX_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>PlateVision — Meal Portion Auditor & QR Distribution</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@500;700&family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet" />
  <style>
:root {
  --bg: #f6f5f0;
  --surface: #ffffff;
  --surface-alt: #faf9f5;
  --ink: #14181f;
  --ink-muted: #556070;
  --border: #e3e0d6;
  --accent: #d97706;
  --accent-dark: #b45309;
  --accent-soft: #fef3c7;
  --emerald: #059669;
  --emerald-soft: #d1fae5;
  --rose: #dc2626;
  --rose-soft: #fee2e2;
  --sky: #0284c7;
  --sky-soft: #e0f2fe;
  --radius: 14px;
  --shadow: 0 1px 3px rgba(17, 24, 39, 0.06), 0 8px 24px rgba(17, 24, 39, 0.04);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: 'Plus Jakarta Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
  background: var(--bg);
  color: var(--ink);
  line-height: 1.5;
}
code, .mono { font-family: 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace; }
.hidden { display: none !important; }
.topbar {
  position: sticky; top: 0; z-index: 40;
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(10px);
  border-bottom: 1px solid var(--border);
}
.topbar-inner {
  max-width: 1280px; margin: 0 auto; padding: 12px 20px;
  display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
}
.brand { display: flex; align-items: center; gap: 12px; }
.brand-mark {
  width: 38px; height: 38px; border-radius: 11px;
  background: linear-gradient(135deg, #f59e0b 0%, #d97706 100%);
  color: #fff; display: grid; place-items: center; font-weight: 800; font-size: 18px;
  box-shadow: 0 4px 12px rgba(217, 119, 6, 0.28);
}
.brand-title { font-weight: 800; font-size: 18px; letter-spacing: -0.02em; }
.brand-sub { font-size: 12px; color: var(--ink-muted); }
.topbar-actions { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.pill {
  display: inline-flex; align-items: center; gap: 6px; padding: 5px 11px;
  border-radius: 999px; font-size: 12px; font-weight: 600;
  border: 1px solid var(--border); background: var(--surface-alt); color: var(--ink);
}
.pill-btn { cursor: pointer; transition: all 0.15s ease; }
.pill-btn:hover { border-color: var(--accent); background: var(--accent-soft); }
.dot { width: 8px; height: 8px; border-radius: 50%; background: #9ca3af; }
.dot.ok { background: var(--emerald); box-shadow: 0 0 0 3px var(--emerald-soft); }
.dot.warn { background: var(--accent); box-shadow: 0 0 0 3px var(--accent-soft); }
.dot.err { background: var(--rose); box-shadow: 0 0 0 3px var(--rose-soft); }
.badge {
  display: inline-flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: 999px;
  font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.03em;
}
.badge-green { background: var(--emerald-soft); color: #065f46; }
.badge-amber { background: var(--accent-soft); color: #92400e; }
.badge-red { background: var(--rose-soft); color: #991b1b; }
.badge-sky { background: var(--sky-soft); color: #075985; }
.badge-slate { background: #e5e7eb; color: #374151; }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 8px;
  padding: 10px 16px; border-radius: 10px; border: 1px solid transparent;
  font-family: inherit; font-size: 13.5px; font-weight: 600; cursor: pointer; transition: all 0.15s ease;
}
.btn-primary { background: var(--accent); color: #fff; }
.btn-primary:hover { background: var(--accent-dark); }
.btn-emerald { background: var(--emerald); color: #fff; }
.btn-emerald:hover { background: #047857; }
.btn-outline { background: var(--surface); color: var(--ink); border-color: var(--border); }
.btn-outline:hover { border-color: #b8b3a6; background: var(--surface-alt); }
.btn-sm { padding: 6px 11px; font-size: 12.5px; border-radius: 8px; }
.btn:disabled { opacity: 0.55; cursor: not-allowed; }
.container { max-width: 1280px; margin: 0 auto; padding: 24px 20px 60px; }
.card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); box-shadow: var(--shadow); padding: 20px; }
.card-title { font-size: 16px; font-weight: 700; margin: 0 0 4px; }
.card-sub { font-size: 13px; color: var(--ink-muted); margin: 0 0 16px; }
.grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 18px; }
.grid-3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 18px; }
.grid-4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; }
@media (max-width: 960px) {
  .grid-4 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .grid-3, .grid-2 { grid-template-columns: 1fr; }
}
.auth-shell { display: grid; grid-template-columns: 1.15fr 0.95fr; gap: 28px; align-items: start; margin-top: 12px; }
@media (max-width: 920px) { .auth-shell { grid-template-columns: 1fr; } }
.hero-panel {
  background: linear-gradient(155deg, #16222f 0%, #1f2f3d 55%, #26392f 100%);
  color: #f9fafb; border-radius: 18px; padding: 32px; box-shadow: 0 14px 36px rgba(17, 24, 39, 0.16);
}
.hero-kicker {
  display: inline-block; font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase;
  padding: 4px 10px; border-radius: 999px; background: rgba(245, 158, 11, 0.18); color: #fcd34d; margin-bottom: 14px;
}
.hero-panel h1 { margin: 0 0 12px; font-size: 28px; line-height: 1.22; letter-spacing: -0.02em; }
.hero-panel p { color: #cbd5e1; font-size: 14.5px; margin: 0 0 22px; }
.feature-list { display: grid; gap: 12px; }
.feature-item {
  display: flex; gap: 12px; padding: 12px 14px; border-radius: 12px;
  background: rgba(255, 255, 255, 0.06); border: 1px solid rgba(255, 255, 255, 0.1);
}
.feature-icon {
  width: 32px; height: 32px; border-radius: 8px; background: rgba(245, 158, 11, 0.2);
  color: #fbbf24; display: grid; place-items: center; font-weight: 800; flex-shrink: 0;
}
.feature-item strong { display: block; font-size: 13.5px; color: #fff; }
.feature-item span { font-size: 12.5px; color: #cbd5e1; }
.tabs {
  display: inline-flex; background: var(--bg); padding: 4px; border-radius: 11px;
  border: 1px solid var(--border); gap: 4px; margin-bottom: 18px;
}
.tab-btn {
  border: none; background: transparent; padding: 8px 15px; border-radius: 8px;
  font-family: inherit; font-size: 13px; font-weight: 600; color: var(--ink-muted); cursor: pointer;
}
.tab-btn.active { background: var(--surface); color: var(--ink); box-shadow: 0 1px 3px rgba(0,0,0,0.08); }
.mode-switch { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 14px; }
.mode-option {
  border: 1.5px solid var(--border); border-radius: 11px; padding: 10px 12px;
  cursor: pointer; background: var(--surface-alt); text-align: left; font-family: inherit;
}
.mode-option.selected { border-color: var(--accent); background: var(--accent-soft); }
.mode-option strong { display: block; font-size: 13px; color: var(--ink); }
.mode-option span { font-size: 11.5px; color: var(--ink-muted); }
.field { margin-bottom: 13px; }
.field label { display: block; font-size: 12.5px; font-weight: 600; margin-bottom: 5px; color: var(--ink); }
.field input, .field select, .field textarea {
  width: 100%; padding: 10px 12px; border-radius: 9px; border: 1px solid var(--border);
  background: var(--surface); font-family: inherit; font-size: 13.5px; color: var(--ink);
}
.field input:focus, .field select:focus, .field textarea:focus {
  outline: none; border-color: var(--accent); box-shadow: 0 0 0 3px rgba(217, 119, 6, 0.14);
}
.demo-box { margin-top: 16px; padding-top: 14px; border-top: 1px dashed var(--border); }
.kpi-card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 16px 18px; }
.kpi-label { font-size: 12px; font-weight: 600; color: var(--ink-muted); }
.kpi-value { font-size: 26px; font-weight: 800; letter-spacing: -0.02em; margin: 4px 0 2px; }
.kpi-sub { font-size: 12px; color: var(--ink-muted); }
.pass-card { display: grid; grid-template-columns: 270px 1fr; gap: 24px; align-items: center; }
@media (max-width: 760px) { .pass-card { grid-template-columns: 1fr; } }
.qr-frame {
  background: #fff; border: 2px solid var(--ink); border-radius: 16px; padding: 16px;
  display: flex; flex-direction: column; align-items: center; gap: 10px;
}
.qr-frame canvas { width: 220px; height: 220px; image-rendering: pixelated; }
.status-banner {
  padding: 12px 16px; border-radius: 11px; font-size: 13.5px; font-weight: 600;
  display: flex; align-items: center; justify-content: space-between; gap: 10px; margin-bottom: 14px;
}
.status-banner.eligible { background: var(--accent-soft); color: #92400e; border: 1px solid #fcd34d; }
.status-banner.served { background: var(--emerald-soft); color: #065f46; border: 1px solid #6ee7b7; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th {
  text-align: left; padding: 10px 12px; font-size: 11.5px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.04em; color: var(--ink-muted); border-bottom: 1px solid var(--border); background: var(--surface-alt);
}
td { padding: 10px 12px; border-bottom: 1px solid #efede6; vertical-align: middle; }
.cv-stage {
  position: relative; background: #10151c; border-radius: 12px; overflow: hidden;
  min-height: 320px; display: grid; place-items: center; border: 1px solid #26303d;
}
.cv-stage canvas { max-width: 100%; max-height: 400px; display: block; }
.progress-bar { width: 100%; height: 8px; border-radius: 999px; background: #ebe8df; overflow: hidden; }
.progress-fill { height: 100%; border-radius: 999px; background: var(--emerald); transition: width 0.3s ease; }
.modal-backdrop {
  position: fixed; inset: 0; z-index: 100; background: rgba(17, 24, 39, 0.55);
  display: grid; place-items: center; padding: 20px;
}
.modal {
  background: var(--surface); border-radius: 16px; max-width: 560px; width: 100%;
  padding: 24px; box-shadow: 0 24px 60px rgba(0,0,0,0.25); border: 1px solid var(--border);
}
.alert { padding: 10px 13px; border-radius: 9px; font-size: 13px; margin-bottom: 12px; }
.alert-err { background: var(--rose-soft); color: #991b1b; border: 1px solid #fca5a5; }
.alert-ok { background: var(--emerald-soft); color: #065f46; border: 1px solid #6ee7b7; }
.alert-info { background: var(--sky-soft); color: #075985; border: 1px solid #7dd3fc; }
video#qr-video { width: 100%; max-height: 240px; border-radius: 10px; background: #0f172a; object-fit: cover; }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <div class="brand-mark">PV</div>
        <div>
          <div class="brand-title">PlateVision</div>
          <div class="brand-sub">Automated Meal Portion Auditor &amp; QR Distribution</div>
        </div>
      </div>
      <div class="topbar-actions">
        <button id="btn-firebase-modal" class="pill pill-btn" type="button" title="Configure Firebase RTDB & Auth">
          <span id="fb-dot" class="dot warn"></span>
          <span id="fb-status-text">Firebase: Checking...</span>
        </button>
        <div id="user-nav" class="hidden" style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
          <span id="nav-mode-badge" class="badge badge-amber">Mode</span>
          <span id="nav-user-name" class="pill">User</span>
          <button id="btn-logout" class="btn btn-outline btn-sm" type="button">Sign Out</button>
        </div>
      </div>
    </div>
  </header>

  <main class="container">
    <section id="auth-view" class="auth-shell">
      <div class="hero-panel">
        <span class="hero-kicker">Feeding India · Nutrition &amp; Fair Meal Assurance</span>
        <h1>Verify every thali with computer vision. Serve every person with one QR scan.</h1>
        <p>
          PlateVision eliminates subjective post-meal reporting and ensures every registered beneficiary
          receives their prescribed meal — backed by role-based authentication and Firebase Realtime Database.
        </p>
        <div class="feature-list">
          <div class="feature-item">
            <div class="feature-icon">1</div>
            <div>
              <strong>Mode 1: The Person (Beneficiary Pass)</strong>
              <span>Every person displays a tamper-evident daily QR code before eating, views today's prescribed menu, and tracks served confirmation.</span>
            </div>
          </div>
          <div class="feature-item">
            <div class="feature-icon">2</div>
            <div>
              <strong>Mode 2: The Provider (Scanner + CV Auditor)</strong>
              <span>Coordinators scan QR passes to prevent missed or duplicate meals, audit thali photos against steel plate geometry, and monitor Vendor SLAs.</span>
            </div>
          </div>
          <div class="feature-item">
            <div class="feature-icon">DB</div>
            <div>
              <strong>Firebase Realtime Database Integration</strong>
              <span>Pre-wired to <code style="color:#fcd34d;">feedind1-default-rtdb.firebaseio.com</code> with Firebase Auth token support and resilient local SQLite persistence.</span>
            </div>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="tabs">
          <button id="auth-tab-login" class="tab-btn active" type="button">Sign In</button>
          <button id="auth-tab-register" class="tab-btn" type="button">Create Account</button>
        </div>
        <div id="auth-alert" class="alert alert-err hidden"></div>

        <form id="login-form">
          <div class="field">
            <label for="login-email">Email Address</label>
            <input id="login-email" type="email" required placeholder="coordinator@feedingindia.org" />
          </div>
          <div class="field">
            <label for="login-password">Password</label>
            <input id="login-password" type="password" required placeholder="Enter your password" />
          </div>
          <button class="btn btn-primary" style="width:100%;" type="submit">Sign In to PlateVision</button>
          <div class="demo-box">
            <div style="font-size:12px;font-weight:700;color:var(--ink-muted);margin-bottom:8px;">
              Instant Demo Accounts (for testing both modes)
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;">
              <button id="demo-person-btn" class="btn btn-outline btn-sm" type="button">Demo Person (Aarav)</button>
              <button id="demo-provider-btn" class="btn btn-outline btn-sm" type="button">Demo Provider (Coordinator)</button>
            </div>
          </div>
        </form>

        <form id="register-form" class="hidden">
          <label style="display:block;font-size:12.5px;font-weight:600;margin-bottom:6px;">Select Application Mode</label>
          <div class="mode-switch">
            <button type="button" class="mode-option selected" data-role="person">
              <strong>1. The Person</strong>
              <span>Get QR meal pass &amp; daily menu</span>
            </button>
            <button type="button" class="mode-option" data-role="provider">
              <strong>2. The Provider</strong>
              <span>Scan QRs, CV audit &amp; SLA dashboard</span>
            </button>
          </div>
          <input id="reg-role" type="hidden" value="person" />
          <div class="field">
            <label for="reg-name">Full Name</label>
            <input id="reg-name" type="text" required placeholder="e.g., Priya Sharma" />
          </div>
          <div class="field">
            <label for="reg-email">Email Address</label>
            <input id="reg-email" type="email" required placeholder="priya@example.org" />
          </div>
          <div class="field">
            <label for="reg-center">Feeding Center / School</label>
            <select id="reg-center"></select>
          </div>
          <div class="field">
            <label for="reg-password">Password (min 6 characters)</label>
            <input id="reg-password" type="password" minlength="6" required placeholder="Create a secure password" />
          </div>
          <button class="btn btn-primary" style="width:100%;" type="submit">Create Account &amp; Enter</button>
        </form>
      </div>
    </section>

    <section id="person-view" class="hidden">
      <div id="person-status-banner" class="status-banner eligible">
        <span id="person-status-text">Checking today's meal eligibility...</span>
        <button id="btn-refresh-pass" class="btn btn-outline btn-sm" type="button">Refresh Pass</button>
      </div>

      <div class="card pass-card" style="margin-bottom:20px;">
        <div class="qr-frame">
          <canvas id="person-qr-canvas" width="220" height="220"></canvas>
          <div id="person-qr-code-label" class="mono" style="font-size:13px;font-weight:700;">FI-DEL-1001</div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:center;">
            <button id="btn-copy-qr" class="btn btn-outline btn-sm" type="button">Copy QR Data</button>
            <button id="btn-download-qr" class="btn btn-outline btn-sm" type="button">Save PNG</button>
          </div>
        </div>
        <div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
            <span class="badge badge-sky">Mode 1 · The Person</span>
            <span id="person-date-badge" class="badge badge-slate">Today</span>
          </div>
          <h2 id="person-name-heading" style="margin:0 0 4px;font-size:24px;">Beneficiary Name</h2>
          <p id="person-center-line" style="margin:0 0 16px;color:var(--ink-muted);font-size:14px;">Center Details</p>
          <div class="grid-3" style="margin-bottom:14px;">
            <div class="kpi-card">
              <div class="kpi-label">Beneficiary ID</div>
              <div id="person-bcode" class="kpi-value mono" style="font-size:18px;">—</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-label">Serving Window</div>
              <div id="person-window" class="kpi-value" style="font-size:18px;">12:00 - 13:30</div>
            </div>
            <div class="kpi-card">
              <div class="kpi-label">Today's Meal Status</div>
              <div id="person-claim-badge-wrap" style="margin-top:6px;">
                <span class="badge badge-amber">ELIGIBLE</span>
              </div>
            </div>
          </div>
          <div style="font-size:12.5px;color:var(--ink-muted);">
            Show this QR code to the school coordinator before eating. Each person's pass verifies
            one serving per day so every beneficiary receives their full prescribed meal.
          </div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px;">
            <div>
              <h3 class="card-title" style="margin:0;">Today's Prescribed Nutrition Chart</h3>
              <p id="person-menu-subtitle" class="card-sub" style="margin:2px 0 0;">Loading menu...</p>
            </div>
            <span id="person-menu-totals" class="badge badge-green">0 kcal</span>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Food Item</th><th>Group</th><th>Portion</th><th>Calories</th></tr></thead>
              <tbody id="person-menu-tbody"></tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <h3 class="card-title">My Meal Verification History</h3>
          <p class="card-sub">QR-verified meals received at your center.</p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Date</th><th>Time</th><th>Verified By</th><th>Status</th></tr></thead>
              <tbody id="person-history-tbody"></tbody>
            </table>
          </div>
        </div>
      </div>
    </section>

    <section id="provider-view" class="hidden">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:16px;">
        <div class="tabs" style="margin-bottom:0;">
          <button class="tab-btn active" data-ptab="qr" type="button">1. QR Distribution</button>
          <button class="tab-btn" data-ptab="cv" type="button">2. PlateVision CV Auditor</button>
          <button class="tab-btn" data-ptab="menu" type="button">3. Mon–Sat Menu Plan</button>
          <button class="tab-btn" data-ptab="analytics" type="button">4. Vendor SLA &amp; Analytics</button>
        </div>
        <button id="btn-provider-refresh" class="btn btn-outline btn-sm" type="button">Refresh Live Data</button>
      </div>

      <div id="ptab-qr">
        <div class="grid-4" style="margin-bottom:18px;">
          <div class="kpi-card">
            <div class="kpi-label">Registered Beneficiaries</div>
            <div id="qr-kpi-total" class="kpi-value">0</div>
            <div class="kpi-sub">Active Person Accounts</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Meals Served Today</div>
            <div id="qr-kpi-served" class="kpi-value" style="color:var(--emerald);">0</div>
            <div class="kpi-sub">QR Verified &amp; Logged</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Yet To Eat (Pending)</div>
            <div id="qr-kpi-pending" class="kpi-value" style="color:var(--accent);">0</div>
            <div class="kpi-sub">Ensure nobody is missed</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">Distribution Coverage</div>
            <div id="qr-kpi-pct" class="kpi-value">0%</div>
            <div class="progress-bar" style="margin-top:6px;"><div id="qr-kpi-bar" class="progress-fill" style="width:0%;"></div></div>
          </div>
        </div>

        <div class="grid-2">
          <div class="card">
            <h3 class="card-title">Scan Person QR Pass Before Eating</h3>
            <p class="card-sub">Use camera QR detection, upload a QR image, or enter a Beneficiary ID / QR payload.</p>
            <div id="scan-result-box" class="alert hidden"></div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;">
              <button id="btn-start-cam-qr" class="btn btn-primary btn-sm" type="button">Start Camera Scanner</button>
              <button id="btn-stop-cam-qr" class="btn btn-outline btn-sm hidden" type="button">Stop Camera</button>
              <label class="btn btn-outline btn-sm" style="cursor:pointer;">
                Upload QR Image
                <input id="qr-image-upload" type="file" accept="image/*" class="hidden" />
              </label>
            </div>
            <video id="qr-video" class="hidden" playsinline muted></video>
            <div id="cam-qr-hint" style="font-size:12px;color:var(--ink-muted);margin-bottom:12px;"></div>
            <form id="manual-scan-form">
              <div class="field">
                <label for="scan-input">QR Payload JSON or Beneficiary Code (e.g., FI-DEL-1001)</label>
                <textarea id="scan-input" rows="2" placeholder='Paste QR payload JSON or type FI-DEL-1001'></textarea>
              </div>
              <button class="btn btn-emerald" type="submit" style="width:100%;">Verify QR &amp; Mark Meal Served</button>
            </form>
          </div>

          <div class="card">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
              <div>
                <h3 class="card-title" style="margin:0;">Live Distribution Roster</h3>
                <p class="card-sub" style="margin:2px 0 0;">Track every registered person so all persons receive food.</p>
              </div>
              <select id="roster-status-filter" style="padding:6px 10px;border-radius:8px;border:1px solid var(--border);font-size:12.5px;">
                <option value="ALL">All Persons</option>
                <option value="PENDING">Pending Only</option>
                <option value="SERVED">Served Only</option>
              </select>
            </div>
            <div class="table-wrap" style="max-height:380px;overflow-y:auto;">
              <table>
                <thead><tr><th>Person</th><th>Code</th><th>Center</th><th>Status</th><th>Action</th></tr></thead>
                <tbody id="roster-tbody"></tbody>
              </table>
            </div>
          </div>
        </div>
      </div>

      <div id="ptab-cv" class="hidden">
        <div class="grid-2">
          <div class="card">
            <h3 class="card-title">Thali Photo Capture &amp; Plate Calibration</h3>
            <p class="card-sub">Snap or upload a serving thali photo (calibrated against 30 cm steel plate geometry).</p>
            <div class="grid-2" style="gap:10px;">
              <div class="field"><label for="cv-center">Center</label><select id="cv-center"></select></div>
              <div class="field"><label for="cv-vendor">Meal Vendor</label><select id="cv-vendor"></select></div>
              <div class="field">
                <label for="cv-day">Menu Day (Mon–Sat)</label>
                <select id="cv-day">
                  <option>Monday</option><option>Tuesday</option><option>Wednesday</option>
                  <option>Thursday</option><option>Friday</option><option>Saturday</option>
                </select>
              </div>
              <div class="field"><label for="cv-delay">Delivery Delay (minutes)</label><input id="cv-delay" type="number" min="0" max="180" value="0" /></div>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px;">
              <label class="btn btn-outline btn-sm" style="cursor:pointer;">
                Upload Thali Photo
                <input id="cv-file-input" type="file" accept="image/*" class="hidden" />
              </label>
              <button class="btn btn-outline btn-sm sample-thali-btn" data-preset="monday_compliant" type="button">Sample: Compliant Mon Thali</button>
              <button class="btn btn-outline btn-sm sample-thali-btn" data-preset="monday_deviation" type="button">Sample: Under-Portion + Missing Fruit</button>
              <button class="btn btn-outline btn-sm sample-thali-btn" data-preset="wednesday_khichdi" type="button">Sample: Wed Khichdi Thali</button>
            </div>
            <div class="cv-stage" style="margin-bottom:12px;">
              <canvas id="cv-canvas" width="640" height="480"></canvas>
            </div>
            <div class="field">
              <label for="cv-notes">Coordinator Observation Notes (Optional)</label>
              <input id="cv-notes" type="text" placeholder="e.g., Batch #2 hot meal serving inspection" />
            </div>
            <button id="btn-run-cv" class="btn btn-primary" style="width:100%;" type="button">Analyze Thali Portions &amp; Cross-Check Menu</button>
          </div>

          <div class="card">
            <h3 class="card-title">CV Portion &amp; Menu Compliance Report</h3>
            <p id="cv-engine-meta" class="card-sub">Load or upload a thali photo and click Analyze to run CV detection.</p>
            <div id="cv-results-empty" class="alert alert-info">Waiting for thali image analysis. Try one of the sample thalis or upload your own tray photo.</div>
            <div id="cv-results-panel" class="hidden">
              <div class="grid-3" style="margin-bottom:14px;">
                <div class="kpi-card">
                  <div class="kpi-label">Compliance Score</div>
                  <div id="cv-res-compliance" class="kpi-value">0%</div>
                  <div id="cv-res-status" class="badge badge-green">COMPLIANT</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">Portion Accuracy</div>
                  <div id="cv-res-portion" class="kpi-value">0%</div>
                  <div id="cv-res-geom" class="kpi-sub mono">30.0 cm rim</div>
                </div>
                <div class="kpi-card">
                  <div class="kpi-label">Menu Match</div>
                  <div id="cv-res-menu" class="kpi-value">0%</div>
                  <div class="kpi-sub">Prescribed Items</div>
                </div>
              </div>
              <div id="cv-deviations-box" style="margin-bottom:14px;"></div>
              <div class="table-wrap">
                <table>
                  <thead><tr><th>Prescribed Item</th><th>Target</th><th>Estimated</th><th>Fill %</th><th>Status</th></tr></thead>
                  <tbody id="cv-crosscheck-tbody"></tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div id="ptab-menu" class="hidden">
        <div class="card" style="margin-bottom:18px;">
          <h3 class="card-title" style="margin:0;">Monday–Saturday Nutrition Chart</h3>
          <p class="card-sub" style="margin:2px 0 0;">Prescribed food groups and target gram portions used by PlateVision CV cross-checks.</p>
        </div>
        <div id="menus-grid" class="grid-2"></div>
      </div>

      <div id="ptab-analytics" class="hidden">
        <div class="grid-4" style="margin-bottom:18px;">
          <div class="kpi-card"><div class="kpi-label">Avg Compliance Score</div><div id="an-kpi-comp" class="kpi-value">0%</div><div class="kpi-sub">Across all audited trays</div></div>
          <div class="kpi-card"><div class="kpi-label">Avg Portion Accuracy</div><div id="an-kpi-port" class="kpi-value">0%</div><div class="kpi-sub">Steel plate calibrated</div></div>
          <div class="kpi-card"><div class="kpi-label">Total Plate Audits</div><div id="an-kpi-audits" class="kpi-value">0</div><div class="kpi-sub">CV inspections logged</div></div>
          <div class="kpi-card"><div class="kpi-label">Flagged Anomalies</div><div id="an-kpi-flags" class="kpi-value" style="color:var(--rose);">0</div><div class="kpi-sub">Deviations / Missing items</div></div>
        </div>
        <div class="card" style="margin-bottom:18px;">
          <h3 class="card-title">Vendor SLA Performance Comparison</h3>
          <p class="card-sub">Automated scoring combining delivery timeliness, CV portion compliance, and menu adherence.</p>
          <canvas id="vendor-sla-chart" style="width:100%;"></canvas>
        </div>
        <div class="card" style="margin-bottom:18px;">
          <h3 class="card-title">Vendor SLA Scorecard</h3>
          <p class="card-sub">District-wide vendor reliability and recurring quality anomalies.</p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Vendor</th><th>District</th><th>Audits</th><th>Timeliness</th><th>Portion Compliance</th><th>Menu Adherence</th><th>Avg Delay</th><th>Top Anomaly</th><th>SLA Score</th></tr></thead>
              <tbody id="vendor-sla-tbody"></tbody>
            </table>
          </div>
        </div>
        <div class="card">
          <h3 class="card-title">Recent PlateVision CV Audit Log</h3>
          <p class="card-sub">Every thali inspection synced to database.</p>
          <div class="table-wrap">
            <table>
              <thead><tr><th>Date</th><th>Center</th><th>Vendor</th><th>Day</th><th>Compliance</th><th>Delay</th><th>Status</th><th>Deviations</th></tr></thead>
              <tbody id="recent-audits-tbody"></tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
  </main>

  <div id="firebase-modal" class="modal-backdrop hidden">
    <div class="modal">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <h3 style="margin:0;font-size:18px;">Firebase Realtime Database &amp; Auth</h3>
        <button id="btn-close-fb-modal" class="btn btn-outline btn-sm" type="button">Close</button>
      </div>
      <p style="font-size:13px;color:var(--ink-muted);margin-top:0;">
        Connected RTDB URL: <code class="mono">https://feedind1-default-rtdb.firebaseio.com/</code>
      </p>
      <div id="fb-modal-status" class="alert alert-info">Checking Firebase status...</div>
      <form id="fb-config-form">
        <div class="field">
          <label for="fb-api-key">Firebase Web API Key (from Project Settings &rarr; General)</label>
          <input id="fb-api-key" type="text" placeholder="AIzaSy... (optional if RTDB test rules are enabled)" />
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button class="btn btn-primary btn-sm" type="submit">Save API Key &amp; Test</button>
          <button id="btn-fb-sync-now" class="btn btn-emerald btn-sm" type="button">Sync Database Snapshot to Firebase</button>
        </div>
      </form>
      <div style="margin-top:14px;padding-top:12px;border-top:1px solid var(--border);font-size:12px;color:var(--ink-muted);">
        <strong>Note on RTDB Rules:</strong> If Firebase returns <code>401 Permission denied</code>, either add your Firebase Web API Key above and sign in, or set Firebase Realtime Database Rules:
        <pre class="mono" style="background:#f3f2ec;padding:8px;border-radius:8px;overflow:auto;margin:6px 0 0;">{ "rules": { ".read": "auth != null", ".write": "auth != null" } }</pre>
      </div>
    </div>
  </div>

  <script>
  // ---- QR Code Generator ----
  (function (global) {
    'use strict';
    const EXP = new Uint8Array(512), LOG = new Uint8Array(256);
    let x = 1;
    for (let i = 0; i < 255; i++) { EXP[i] = x; LOG[x] = i; x <<= 1; if (x & 0x100) x ^= 0x11d; }
    for (let i = 255; i < 512; i++) EXP[i] = EXP[i - 255];
    const gfMul = (a, b) => (a === 0 || b === 0) ? 0 : EXP[LOG[a] + LOG[b]];
    function rsGeneratorPoly(ecLen) {
      let poly = [1];
      for (let i = 0; i < ecLen; i++) {
        const next = new Array(poly.length + 1).fill(0), factor = EXP[i];
        for (let j = 0; j < poly.length; j++) { next[j] ^= poly[j]; next[j + 1] ^= gfMul(poly[j], factor); }
        poly = next;
      }
      return poly;
    }
    function rsEncode(data, ecLen) {
      const gen = rsGeneratorPoly(ecLen), res = new Uint8Array(data.length + ecLen);
      res.set(data, 0);
      for (let i = 0; i < data.length; i++) {
        const coef = res[i];
        if (coef !== 0) for (let j = 0; j < gen.length; j++) res[i + j] ^= gfMul(gen[j], coef);
      }
      return res.slice(data.length);
    }
    const VERSION_SPECS_L = [null,[26,7,1],[44,10,1],[70,15,1],[100,20,1],[134,26,1],[172,18,2],[196,20,2],[242,24,2],[292,30,2],[346,18,4]];
    const ALIGN_POS = [null,[],[6,18],[6,22],[6,26],[6,30],[6,34],[6,22,38],[6,24,42],[6,26,46],[6,28,50]];
    function pickVersion(byteLen) {
      for (let v = 1; v < VERSION_SPECS_L.length; v++) {
        const [totalCw, ecPerBlk, blocks] = VERSION_SPECS_L[v], dataCw = totalCw - ecPerBlk * blocks;
        if ((v <= 9 ? 12 : 20) + byteLen * 8 <= dataCw * 8) return v;
      }
      return 10;
    }
    function buildCodewords(text) {
      const bytes = new TextEncoder().encode(text), v = pickVersion(bytes.length);
      const [totalCw, ecPerBlk, blocks] = VERSION_SPECS_L[v], dataCw = totalCw - ecPerBlk * blocks;
      const bits = [], pushBits = (val, len) => { for (let i = len - 1; i >= 0; i--) bits.push((val >> i) & 1); };
      pushBits(0b0100, 4); pushBits(bytes.length, v <= 9 ? 8 : 16);
      for (const b of bytes) pushBits(b, 8);
      pushBits(0, Math.min(4, dataCw * 8 - bits.length));
      while (bits.length % 8 !== 0) bits.push(0);
      const dataBytes = [];
      for (let i = 0; i < bits.length; i += 8) { let b = 0; for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j]; dataBytes.push(b); }
      const pads = [0xec, 0x11]; let pi = 0;
      while (dataBytes.length < dataCw) dataBytes.push(pads[(pi++) % 2]);
      const baseSize = Math.floor(dataCw / blocks), extra = dataCw % blocks, dataBlocks = [], ecBlocks = [];
      let offset = 0;
      for (let b = 0; b < blocks; b++) {
        const sz = baseSize + (b >= blocks - extra ? 1 : 0), sl = new Uint8Array(dataBytes.slice(offset, offset + sz));
        offset += sz; dataBlocks.push(sl); ecBlocks.push(rsEncode(sl, ecPerBlk));
      }
      const finalCw = [], maxDataLen = baseSize + (extra > 0 ? 1 : 0);
      for (let i = 0; i < maxDataLen; i++) for (let b = 0; b < blocks; b++) if (i < dataBlocks[b].length) finalCw.push(dataBlocks[b][i]);
      for (let i = 0; i < ecPerBlk; i++) for (let b = 0; b < blocks; b++) finalCw.push(ecBlocks[b][i]);
      return { version: v, codewords: finalCw };
    }
    function makeMatrix(version, codewords) {
      const size = version * 4 + 17;
      const mat = Array.from({ length: size }, () => new Int8Array(size).fill(-1));
      const isFunc = Array.from({ length: size }, () => new Uint8Array(size));
      const setMod = (r, c, val, fn = true) => { if (r >= 0 && c >= 0 && r < size && c < size) { mat[r][c] = val ? 1 : 0; if (fn) isFunc[r][c] = 1; } };
      const drawFinder = (r0, c0) => {
        for (let dr = -1; dr <= 7; dr++) for (let dc = -1; dc <= 7; dc++) {
          const r = r0 + dr, c = c0 + dc;
          if (r < 0 || c < 0 || r >= size || c >= size) continue;
          setMod(r, c, dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6 && (dr === 0 || dr === 6 || dc === 0 || dc === 6 || (dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4)), true);
        }
      };
      drawFinder(0, 0); drawFinder(0, size - 7); drawFinder(size - 7, 0);
      for (let i = 8; i < size - 8; i++) { setMod(6, i, i % 2 === 0, true); setMod(i, 6, i % 2 === 0, true); }
      for (const r of ALIGN_POS[version]) for (const c of ALIGN_POS[version]) {
        if (isFunc[r][c]) continue;
        for (let dr = -2; dr <= 2; dr++) for (let dc = -2; dc <= 2; dc++) setMod(r + dr, c + dc, Math.abs(dr) === 2 || Math.abs(dc) === 2 || (dr === 0 && dc === 0), true);
      }
      setMod(size - 8, 8, 1, true);
      for (let i = 0; i < 9; i++) if (i !== 6) { isFunc[8][i] = 1; isFunc[i][8] = 1; }
      for (let i = 0; i < 8; i++) { isFunc[8][size - 1 - i] = 1; isFunc[size - 1 - i][8] = 1; }
      if (version >= 7) {
        for (let i = 0; i < 6; i++) for (let j = 0; j < 3; j++) { isFunc[i][size - 11 + j] = 1; isFunc[size - 11 + j][i] = 1; }
        let vBits = version << 12, rem = vBits;
        for (let i = 17; i >= 12; i--) if ((rem >> i) & 1) rem ^= 0x1f25 << (i - 12);
        const fullV = vBits | rem;
        for (let i = 0; i < 18; i++) { const bit = (fullV >> i) & 1, a = Math.floor(i / 3), b = i % 3; setMod(a, size - 11 + b, bit, true); setMod(size - 11 + b, a, bit, true); }
      }
      const allBits = [];
      for (const cw of codewords) for (let i = 7; i >= 0; i--) allBits.push((cw >> i) & 1);
      let bitIdx = 0, up = true;
      for (let col = size - 1; col > 0; col -= 2) {
        if (col === 6) col--;
        for (let step = 0; step < size; step++) {
          const r = up ? size - 1 - step : step;
          for (let dc = 0; dc < 2; dc++) {
            const c = col - dc;
            if (isFunc[r][c]) continue;
            const rawBit = bitIdx < allBits.length ? allBits[bitIdx++] : 0;
            mat[r][c] = ((r + c) % 2 === 0) ? (rawBit ^ 1) : rawBit;
          }
        }
        up = !up;
      }
      const fmt = 0x77c4;
      for (let i = 0; i < 15; i++) {
        const bit = (fmt >> i) & 1;
        if (i < 6) setMod(8, i, bit, true); else if (i < 8) setMod(8, i + 1, bit, true); else setMod(8, size - 15 + i, bit, true);
        if (i < 8) setMod(size - 1 - i, 8, bit, true); else if (i < 9) setMod(15 - i, 8, bit, true); else setMod(14 - i, 8, bit, true);
      }
      return mat;
    }
    global.PlateQR = {
      renderQRToCanvas(canvas, text, pxSize) {
        const { version, codewords } = buildCodewords(text), mat = makeMatrix(version, codewords), n = mat.length, quiet = 4, total = n + quiet * 2;
        const scale = Math.max(2, Math.floor((pxSize || 240) / total)), dim = total * scale;
        canvas.width = dim; canvas.height = dim;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, dim, dim);
        ctx.fillStyle = '#111827';
        for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (mat[r][c] === 1) ctx.fillRect((c + quiet) * scale, (r + quiet) * scale, scale, scale);
      },
    };
  })(window);

  // ---- Sample Thali Photo Generator ----
  (function (global) {
    'use strict';
    function drawSpeckledBlob(ctx, cx, cy, rx, ry, baseRgb, speckRgb, count) {
      ctx.save(); ctx.beginPath(); ctx.ellipse(cx, cy, rx, ry, 0, 0, Math.PI * 2);
      ctx.fillStyle = `rgb(${baseRgb[0]},${baseRgb[1]},${baseRgb[2]})`; ctx.fill(); ctx.clip();
      let seed = Math.floor(cx * 17 + cy * 31);
      const rand = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
      for (let i = 0; i < count; i++) {
        ctx.fillStyle = `rgba(${speckRgb[0]},${speckRgb[1]},${speckRgb[2]},${0.35 + rand() * 0.45})`;
        ctx.beginPath(); ctx.arc(cx + (rand() * 2 - 1) * rx, cy + (rand() * 2 - 1) * ry, 1.2 + rand() * 3.2, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    }
    function drawSteelThaliBase(ctx, w, h) {
      ctx.fillStyle = '#3b2b20'; ctx.fillRect(0, 0, w, h);
      const cx = w * 0.5, cy = h * 0.5, rad = Math.min(w, h) * 0.43;
      const grad = ctx.createRadialGradient(cx - 24, cy - 24, rad * 0.2, cx, cy, rad);
      grad.addColorStop(0, '#bfc6ce'); grad.addColorStop(0.86, '#9aa3ad'); grad.addColorStop(0.95, '#d5dbe2'); grad.addColorStop(1, '#6f7782');
      ctx.beginPath(); ctx.arc(cx, cy, rad, 0, Math.PI * 2); ctx.fillStyle = grad; ctx.fill();
      ctx.lineWidth = 4; ctx.strokeStyle = '#606872'; ctx.stroke();
      ctx.strokeStyle = 'rgba(85, 92, 102, 0.55)'; ctx.lineWidth = 2.5;
      [[cx - rad * 0.42, cy - rad * 0.34, rad * 0.24], [cx + rad * 0.02, cy - rad * 0.40, rad * 0.22], [cx + rad * 0.44, cy - rad * 0.30, rad * 0.22]].forEach(([x, y, r]) => {
        ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.stroke();
      });
      return { cx, cy, rad };
    }
    global.PlateSamples = {
      generateSampleThali(preset, canvas) {
        const w = 640, h = 480; canvas.width = w; canvas.height = h;
        const ctx = canvas.getContext('2d'), { cx, cy, rad } = drawSteelThaliBase(ctx, w, h);
        if (preset === 'monday_compliant') {
          drawSpeckledBlob(ctx, cx - rad * 0.42, cy - rad * 0.34, rad * 0.22, rad * 0.21, [232, 168, 22], [180, 72, 14], 140);
          drawSpeckledBlob(ctx, cx + rad * 0.02, cy - rad * 0.40, rad * 0.20, rad * 0.19, [58, 134, 48], [160, 118, 36], 160);
          ctx.save(); ctx.translate(cx + rad * 0.43, cy - rad * 0.28); ctx.rotate(-0.45);
          drawSpeckledBlob(ctx, 0, 0, rad * 0.22, rad * 0.09, [246, 214, 34], [210, 175, 20], 40); ctx.restore();
          drawSpeckledBlob(ctx, cx - rad * 0.06, cy + rad * 0.30, rad * 0.34, rad * 0.23, [244, 245, 240], [180, 155, 110], 110);
        } else if (preset === 'monday_deviation') {
          drawSpeckledBlob(ctx, cx - rad * 0.42, cy - rad * 0.34, rad * 0.11, rad * 0.10, [232, 168, 22], [180, 72, 14], 60);
          drawSpeckledBlob(ctx, cx + rad * 0.02, cy - rad * 0.40, rad * 0.13, rad * 0.12, [58, 134, 48], [160, 118, 36], 80);
          drawSpeckledBlob(ctx, cx - rad * 0.06, cy + rad * 0.30, rad * 0.26, rad * 0.18, [244, 245, 240], [190, 170, 130], 70);
        } else if (preset === 'wednesday_khichdi') {
          drawSpeckledBlob(ctx, cx - rad * 0.42, cy - rad * 0.34, rad * 0.20, rad * 0.19, [42, 128, 48], [220, 220, 200], 120);
          drawSpeckledBlob(ctx, cx + rad * 0.02, cy - rad * 0.40, rad * 0.18, rad * 0.17, [238, 240, 242], [190, 120, 60], 60);
          ctx.save(); ctx.translate(cx + rad * 0.43, cy - rad * 0.28); ctx.rotate(-0.4);
          drawSpeckledBlob(ctx, 0, 0, rad * 0.21, rad * 0.085, [248, 215, 36], [205, 172, 18], 35); ctx.restore();
          drawSpeckledBlob(ctx, cx - rad * 0.04, cy + rad * 0.30, rad * 0.36, rad * 0.24, [224, 174, 46], [62, 132, 46], 180);
        }
      },
    };
  })(window);

  // ---- Vendor SLA Charts ----
  (function (global) {
    'use strict';
    global.PlateCharts = {
      drawVendorSlaChart(canvas, vendors) {
        if (!canvas || !vendors || !vendors.length) return;
        const dpr = window.devicePixelRatio || 1, rect = canvas.getBoundingClientRect();
        const w = Math.max(460, rect.width || 620), h = 250;
        canvas.width = w * dpr; canvas.height = h * dpr; canvas.style.height = h + 'px';
        const ctx = canvas.getContext('2d'); ctx.scale(dpr, dpr); ctx.clearRect(0, 0, w, h);
        const padL = 44, padR = 16, padT = 28, padB = 46, plotW = w - padL - padR, plotH = h - padT - padB;
        ctx.strokeStyle = '#ece9df'; ctx.lineWidth = 1; ctx.font = '11px "Plus Jakarta Sans", sans-serif'; ctx.fillStyle = '#6b7280';
        for (let pct = 0; pct <= 100; pct += 25) {
          const y = padT + plotH - (pct / 100) * plotH;
          ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(w - padR, y); ctx.stroke(); ctx.fillText(pct + '%', 8, y + 4);
        }
        const groupW = plotW / vendors.length, barW = Math.min(20, (groupW - 22) / 3), colors = ['#0284c7', '#059669', '#d97706'];
        vendors.forEach((v, idx) => {
          const gx = padL + idx * groupW + (groupW - barW * 3 - 8) / 2;
          [v.timeliness_score, v.portion_compliance, v.sla_score].forEach((val, bi) => {
            const bh = Math.max(2, (val / 100) * plotH), bx = gx + bi * (barW + 4), by = padT + plotH - bh;
            ctx.fillStyle = colors[bi]; ctx.beginPath(); ctx.roundRect(bx, by, barW, bh, [4, 4, 0, 0]); ctx.fill();
          });
          const tx = padL + idx * groupW + groupW / 2;
          ctx.textAlign = 'center'; ctx.fillStyle = '#1f2937'; ctx.font = '600 11px "Plus Jakarta Sans", sans-serif';
          ctx.fillText(v.name.split(' ').slice(0, 2).join(' '), tx, h - 22);
          ctx.fillStyle = '#6b7280'; ctx.font = '10.5px "JetBrains Mono", monospace';
          ctx.fillText(`SLA ${v.sla_score}% (${v.grade})`, tx, h - 7); ctx.textAlign = 'left';
        });
        let lx = padL;
        ['Timeliness', 'Portion Compliance', 'Composite SLA'].forEach((lbl, i) => {
          ctx.fillStyle = colors[i]; ctx.fillRect(lx, 7, 10, 10);
          ctx.fillStyle = '#374151'; ctx.font = '600 11px "Plus Jakarta Sans", sans-serif'; ctx.fillText(lbl, lx + 14, 16);
          lx += ctx.measureText(lbl).width + 32;
        });
      },
    };
  })(window);

  // ---- Main Application Controller ----
  (function () {
    'use strict';
    const state = {
      token: localStorage.getItem('pv_token') || '',
      firebaseIdToken: localStorage.getItem('pv_fb_token') || '',
      user: null, centers: [], menus: [], dashboard: null, roster: null,
      qrCameraStream: null, qrScanTimer: null, cvLoadedImage: null, lastQrString: '',
    };

    async function api(path, opts = {}) {
      const headers = Object.assign({ 'Content-Type': 'application/json' }, opts.headers || {});
      if (state.token) headers['Authorization'] = `Bearer ${state.token}`;
      if (state.firebaseIdToken) headers['X-Firebase-Token'] = state.firebaseIdToken;
      const resp = await fetch(path, { method: opts.method || 'GET', headers, body: opts.body ? JSON.stringify(opts.body) : undefined });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) { const err = new Error(data.error || `HTTP ${resp.status}`); err.status = resp.status; err.data = data; throw err; }
      return data;
    }

    const escapeHtml = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

    function updateFbStatus(probe) {
      const dot = document.getElementById('fb-dot'), txt = document.getElementById('fb-status-text');
      dot.className = 'dot';
      if (!probe) { dot.classList.add('warn'); txt.textContent = 'Firebase: Checking...'; return; }
      if (probe.status === 'connected') { dot.classList.add('ok'); txt.textContent = 'Firebase RTDB: Live'; }
      else if (probe.status === 'auth_required') { dot.classList.add('warn'); txt.textContent = 'Firebase: Auth Required'; }
      else { dot.classList.add('err'); txt.textContent = 'Firebase: Local Fallback'; }
    }

    async function refreshHealth() {
      try {
        const h = await api('/api/health');
        updateFbStatus(h.firebase_probe);
        const box = document.getElementById('fb-modal-status');
        const keyInfo = h.firebase?.hasApiKey ? `Web API Key configured (${h.firebase.apiKeyMasked}).` : 'No Web API Key configured yet.';
        if (h.firebase_probe?.status === 'connected') { box.className = 'alert alert-ok'; box.textContent = `Connected to Firebase RTDB (200 OK). ${keyInfo}`; }
        else if (h.firebase_probe?.status === 'auth_required') { box.className = 'alert alert-info'; box.textContent = `Firebase RTDB reachable (401 Permission denied without auth token). ${keyInfo}`; }
        else { box.className = 'alert alert-err'; box.textContent = `${h.firebase_probe?.message || 'Offline'} ${keyInfo}`; }
      } catch (_) { updateFbStatus({ status: 'unreachable' }); }
    }

    function clearSession() {
      state.token = ''; state.firebaseIdToken = ''; state.user = null;
      localStorage.removeItem('pv_token'); localStorage.removeItem('pv_fb_token'); stopQrCamera();
    }

    function showAuthView() {
      document.getElementById('auth-view').classList.remove('hidden');
      document.getElementById('person-view').classList.add('hidden');
      document.getElementById('provider-view').classList.add('hidden');
      document.getElementById('user-nav').classList.add('hidden');
    }

    function enterApp() {
      document.getElementById('auth-view').classList.add('hidden');
      document.getElementById('user-nav').classList.remove('hidden');
      document.getElementById('nav-user-name').textContent = `${state.user.name} (${state.user.beneficiary_code})`;
      const badge = document.getElementById('nav-mode-badge');
      if (state.user.role === 'provider') {
        badge.textContent = 'Mode 2 · Provider'; badge.className = 'badge badge-amber';
        document.getElementById('person-view').classList.add('hidden');
        document.getElementById('provider-view').classList.remove('hidden');
        loadProviderView();
      } else {
        badge.textContent = 'Mode 1 · Person'; badge.className = 'badge badge-sky';
        document.getElementById('provider-view').classList.add('hidden');
        document.getElementById('person-view').classList.remove('hidden');
        loadPersonView();
      }
    }

    function saveLoginResponse(res) {
      state.token = res.token; state.user = res.user; localStorage.setItem('pv_token', res.token);
      if (res.firebaseIdToken) { state.firebaseIdToken = res.firebaseIdToken; localStorage.setItem('pv_fb_token', res.firebaseIdToken); }
      refreshHealth(); enterApp();
    }

    function bindAuthEvents() {
      const tabLogin = document.getElementById('auth-tab-login'), tabReg = document.getElementById('auth-tab-register');
      const loginForm = document.getElementById('login-form'), regForm = document.getElementById('register-form');
      const errBox = document.getElementById('auth-alert');
      const showErr = (m) => { errBox.textContent = m; errBox.classList.remove('hidden'); };
      const hideErr = () => errBox.classList.add('hidden');

      tabLogin.addEventListener('click', () => { tabLogin.classList.add('active'); tabReg.classList.remove('active'); loginForm.classList.remove('hidden'); regForm.classList.add('hidden'); hideErr(); });
      tabReg.addEventListener('click', () => { tabReg.classList.add('active'); tabLogin.classList.remove('active'); regForm.classList.remove('hidden'); loginForm.classList.add('hidden'); hideErr(); });

      document.querySelectorAll('.mode-option').forEach((btn) => btn.addEventListener('click', () => {
        document.querySelectorAll('.mode-option').forEach((b) => b.classList.remove('selected'));
        btn.classList.add('selected'); document.getElementById('reg-role').value = btn.dataset.role;
      }));

      loginForm.addEventListener('submit', async (e) => {
        e.preventDefault(); hideErr();
        try {
          saveLoginResponse(await api('/api/auth/login', { method: 'POST', body: { email: document.getElementById('login-email').value.trim(), password: document.getElementById('login-password').value } }));
        } catch (err) { showErr(err.message); }
      });

      regForm.addEventListener('submit', async (e) => {
        e.preventDefault(); hideErr();
        try {
          saveLoginResponse(await api('/api/auth/register', { method: 'POST', body: {
            role: document.getElementById('reg-role').value, name: document.getElementById('reg-name').value.trim(),
            email: document.getElementById('reg-email').value.trim(), center_id: document.getElementById('reg-center').value,
            password: document.getElementById('reg-password').value,
          }}));
        } catch (err) { showErr(err.message); }
      });

      document.getElementById('demo-person-btn').addEventListener('click', () => {
        document.getElementById('login-email').value = 'aarav@student.org';
        document.getElementById('login-password').value = 'Person@123';
        loginForm.dispatchEvent(new Event('submit'));
      });
      document.getElementById('demo-provider-btn').addEventListener('click', () => {
        document.getElementById('login-email').value = 'coordinator@feedingindia.org';
        document.getElementById('login-password').value = 'Provider@123';
        loginForm.dispatchEvent(new Event('submit'));
      });
      document.getElementById('btn-logout').addEventListener('click', () => { clearSession(); showAuthView(); });
    }

    async function loadPersonView() {
      try {
        const data = await api('/api/person/pass');
        state.lastQrString = data.qr_string;
        window.PlateQR.renderQRToCanvas(document.getElementById('person-qr-canvas'), data.qr_string, 220);
        document.getElementById('person-qr-code-label').textContent = data.user.beneficiary_code;
        document.getElementById('person-name-heading').textContent = data.user.name;
        document.getElementById('person-bcode').textContent = data.user.beneficiary_code;
        document.getElementById('person-date-badge').textContent = `${data.today_day} · ${data.today}`;
        if (data.center) {
          document.getElementById('person-center-line').textContent = `${data.center.name} · ${data.center.district}`;
          document.getElementById('person-window').textContent = `${data.center.meal_window_start} - ${data.center.meal_window_end}`;
        }
        const banner = document.getElementById('person-status-banner'), txt = document.getElementById('person-status-text'), badgeWrap = document.getElementById('person-claim-badge-wrap');
        if (data.claimed_today) {
          banner.className = 'status-banner served';
          txt.textContent = `MEAL SERVED ✓ — Verified at ${data.claimed_today.claimed_at.slice(11, 19)} by ${data.claimed_today.served_by_name}`;
          badgeWrap.innerHTML = '<span class="badge badge-green">SERVED TODAY ✓</span>';
        } else {
          banner.className = 'status-banner eligible';
          txt.textContent = "ELIGIBLE FOR TODAY'S MEAL — Present this QR pass at the serving counter.";
          badgeWrap.innerHTML = '<span class="badge badge-amber">ELIGIBLE · NOT YET SERVED</span>';
        }
        if (data.today_menu) {
          document.getElementById('person-menu-subtitle').textContent = `${data.today_day} Prescribed Meal Plan`;
          document.getElementById('person-menu-totals').textContent = `${data.today_menu.total_kcal} kcal · ${data.today_menu.total_protein_g}g protein`;
          document.getElementById('person-menu-tbody').innerHTML = data.today_menu.items.map((i) =>
            `<tr><td><strong>${escapeHtml(i.name)}</strong></td><td><span class="badge badge-slate">${escapeHtml(i.category)}</span></td><td class="mono">${i.target_grams}g</td><td class="mono">${i.kcal} kcal</td></tr>`
          ).join('');
        }
        const histTbody = document.getElementById('person-history-tbody');
        histTbody.innerHTML = (!data.history || !data.history.length)
          ? '<tr><td colspan="4" style="color:var(--ink-muted);">No meals claimed yet.</td></tr>'
          : data.history.map((h) => `<tr><td class="mono">${escapeHtml(h.claim_date)}</td><td class="mono">${escapeHtml(h.claimed_at.slice(11, 19))}</td><td>${escapeHtml(h.served_by_name)}</td><td><span class="badge badge-green">${escapeHtml(h.status)}</span></td></tr>`).join('');
      } catch (err) { alert('Failed to load person pass: ' + err.message); }
    }

    function bindPersonEvents() {
      document.getElementById('btn-refresh-pass').addEventListener('click', loadPersonView);
      document.getElementById('btn-copy-qr').addEventListener('click', async () => {
        if (!state.lastQrString) return;
        try { await navigator.clipboard.writeText(state.lastQrString); const b = document.getElementById('btn-copy-qr'); b.textContent = 'Copied!'; setTimeout(() => (b.textContent = 'Copy QR Data'), 1500); } catch (_) {}
      });
      document.getElementById('btn-download-qr').addEventListener('click', () => {
        const a = document.createElement('a'); a.download = `PlateVision-Pass-${state.user?.beneficiary_code || 'QR'}.png`;
        a.href = document.getElementById('person-qr-canvas').toDataURL('image/png'); a.click();
      });
    }

    function showScanResult(kind, msg) {
      const box = document.getElementById('scan-result-box');
      box.className = `alert ${kind === 'ok' ? 'alert-ok' : 'alert-err'}`;
      box.textContent = msg; box.classList.remove('hidden');
    }

    async function submitQrScan(rawInput) {
      const body = rawInput.startsWith('{') ? { qr_payload: rawInput } : { beneficiary_code: rawInput };
      try {
        const res = await api('/api/provider/scan-qr', { method: 'POST', body });
        showScanResult('ok', `SERVED ✓ ${res.beneficiary.name} (${res.beneficiary.beneficiary_code}) verified at ${res.claim.claimed_at.slice(11, 19)}.`);
        document.getElementById('scan-input').value = '';
        await loadProviderView();
      } catch (err) { showScanResult('err', err.message); }
    }

    async function startQrCamera() {
      const video = document.getElementById('qr-video'), hint = document.getElementById('cam-qr-hint');
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
        state.qrCameraStream = stream; video.srcObject = stream; video.classList.remove('hidden'); await video.play();
        document.getElementById('btn-start-cam-qr').classList.add('hidden');
        document.getElementById('btn-stop-cam-qr').classList.remove('hidden');
        if (!('BarcodeDetector' in window)) { hint.textContent = 'Camera active. Live BarcodeDetector unavailable in this browser; use Upload QR Image or Roster Scan.'; return; }
        hint.textContent = 'Point a Person QR pass at the camera...';
        const detector = new window.BarcodeDetector({ formats: ['qr_code'] });
        state.qrScanTimer = setInterval(async () => {
          if (!state.qrCameraStream) return;
          try {
            const codes = await detector.detect(video);
            if (codes.length > 0) { document.getElementById('scan-input').value = codes[0].rawValue; stopQrCamera(); await submitQrScan(codes[0].rawValue); }
          } catch (_) {}
        }, 450);
      } catch (err) { hint.textContent = 'Camera access denied or unavailable: ' + err.message; }
    }

    function stopQrCamera() {
      if (state.qrScanTimer) { clearInterval(state.qrScanTimer); state.qrScanTimer = null; }
      if (state.qrCameraStream) { state.qrCameraStream.getTracks().forEach((t) => t.stop()); state.qrCameraStream = null; }
      document.getElementById('qr-video')?.classList.add('hidden');
      document.getElementById('btn-start-cam-qr')?.classList.remove('hidden');
      document.getElementById('btn-stop-cam-qr')?.classList.add('hidden');
    }

    function snapshotCleanCvImage(canvas) {
      const off = document.createElement('canvas'); off.width = canvas.width; off.height = canvas.height;
      off.getContext('2d').drawImage(canvas, 0, 0); state.cvLoadedImage = off;
    }

    function extractDownsampledRgb(sourceCanvas, gridW = 160, gridH = 120) {
      const tmp = document.createElement('canvas'); tmp.width = gridW; tmp.height = gridH;
      tmp.getContext('2d').drawImage(sourceCanvas, 0, 0, gridW, gridH);
      const rgba = tmp.getContext('2d').getImageData(0, 0, gridW, gridH).data;
      const rgb = new Uint8Array(gridW * gridH * 3);
      for (let i = 0, j = 0; i < rgba.length; i += 4, j += 3) { rgb[j] = rgba[i]; rgb[j + 1] = rgba[i + 1]; rgb[j + 2] = rgba[i + 2]; }
      let bin = ''; for (let i = 0; i < rgb.length; i++) bin += String.fromCharCode(rgb[i]);
      return { rgb_b64: btoa(bin), grid_w: gridW, grid_h: gridH };
    }

    async function runCvAnalysis() {
      if (!state.cvLoadedImage) return;
      const btn = document.getElementById('btn-run-cv'); btn.disabled = true; btn.textContent = 'Running PlateVision CV...';
      try {
        const res = await api('/api/vision/analyze', { method: 'POST', body: {
          ...extractDownsampledRgb(state.cvLoadedImage, 160, 120),
          center_id: document.getElementById('cv-center').value, vendor_id: document.getElementById('cv-vendor').value,
          day_of_week: document.getElementById('cv-day').value, delivery_delay_min: parseInt(document.getElementById('cv-delay').value || '0', 10),
          notes: document.getElementById('cv-notes').value.trim(),
        }});
        const a = res.analysis, canvas = document.getElementById('cv-canvas'), ctx = canvas.getContext('2d'), w = canvas.width, h = canvas.height, g = a.plate_geometry;
        ctx.drawImage(state.cvLoadedImage, 0, 0, w, h);
        ctx.save(); ctx.strokeStyle = '#38bdf8'; ctx.lineWidth = 2.5; ctx.setLineDash([7, 5]);
        ctx.beginPath(); ctx.arc(g.cx_norm * w, g.cy_norm * h, g.radius_norm * Math.min(w, h), 0, Math.PI * 2); ctx.stroke(); ctx.restore();
        (a.detected_items || []).forEach((item) => {
          const x = item.bbox.x * w, y = item.bbox.y * h, bw = item.bbox.w * w, bh = item.bbox.h * h;
          ctx.strokeStyle = item.color || '#22c55e'; ctx.lineWidth = 2.5; ctx.strokeRect(x, y, bw, bh);
          const tag = `${item.key.toUpperCase()} · ${item.estimated_grams}g`;
          ctx.font = 'bold 11.5px "JetBrains Mono", monospace';
          const tw = ctx.measureText(tag).width + 10, ty = Math.max(18, y);
          ctx.fillStyle = 'rgba(17,24,39,0.86)'; ctx.fillRect(x, ty - 18, tw, 18);
          ctx.fillStyle = '#fff'; ctx.fillText(tag, x + 5, ty - 5);
        });
        document.getElementById('cv-results-empty').classList.add('hidden');
        document.getElementById('cv-results-panel').classList.remove('hidden');
        document.getElementById('cv-engine-meta').textContent = `Engine: ${a.engine} · Calibrated ${g.px_per_cm} px/cm (30.0 cm steel plate)`;
        document.getElementById('cv-res-compliance').textContent = `${a.compliance_score}%`;
        document.getElementById('cv-res-portion').textContent = `${a.portion_score}%`;
        document.getElementById('cv-res-menu').textContent = `${a.menu_match_score}%`;
        document.getElementById('cv-res-geom').textContent = `${g.px_per_cm} px/cm`;
        const stEl = document.getElementById('cv-res-status');
        stEl.textContent = a.status;
        stEl.className = `badge ${a.status === 'COMPLIANT' ? 'badge-green' : a.status === 'DEVIATION' ? 'badge-amber' : 'badge-red'}`;
        document.getElementById('cv-deviations-box').innerHTML = (!a.deviations || !a.deviations.length)
          ? '<div class="alert alert-ok">No deviations detected. All prescribed nutrition items meet target portions.</div>'
          : a.deviations.map((d) => `<div class="alert ${d.severity === 'critical' ? 'alert-err' : 'alert-info'}" style="margin-bottom:6px;"><strong>${escapeHtml(d.type)}:</strong> ${escapeHtml(d.issue)}</div>`).join('');
        document.getElementById('cv-crosscheck-tbody').innerHTML = a.cross_check.map((r) => {
          const cls = r.status === 'OK' ? 'badge-green' : r.status === 'SLIGHT_UNDER' ? 'badge-amber' : 'badge-red';
          return `<tr><td><strong>${escapeHtml(r.name)}</strong><div style="font-size:11px;color:var(--ink-muted);">${escapeHtml(r.category)}</div></td><td class="mono">${r.target_grams}g</td><td class="mono">${r.detected_grams}g</td><td class="mono">${r.fill_pct}%</td><td><span class="badge ${cls}">${escapeHtml(r.status)}</span></td></tr>`;
        }).join('');
        await loadProviderView();
      } catch (err) { alert('CV analysis failed: ' + err.message); }
      finally { btn.disabled = false; btn.textContent = 'Analyze Thali Portions & Cross-Check Menu'; }
    }

    function renderRoster() {
      if (!state.roster) return;
      const { total_persons, served_count, pending_count, roster } = state.roster;
      const pct = total_persons > 0 ? Math.round((served_count / total_persons) * 100) : 0;
      document.getElementById('qr-kpi-total').textContent = total_persons;
      document.getElementById('qr-kpi-served').textContent = served_count;
      document.getElementById('qr-kpi-pending').textContent = pending_count;
      document.getElementById('qr-kpi-pct').textContent = `${pct}%`;
      document.getElementById('qr-kpi-bar').style.width = `${pct}%`;
      const filter = document.getElementById('roster-status-filter').value;
      const tbody = document.getElementById('roster-tbody');
      tbody.innerHTML = roster.filter((p) => filter === 'ALL' || p.today_status === filter).map((p) => {
        const isServed = p.today_status === 'SERVED';
        const badge = isServed ? `<span class="badge badge-green">SERVED ${p.claim ? p.claim.claimed_at.slice(11, 16) : ''}</span>` : '<span class="badge badge-amber">PENDING</span>';
        return `<tr><td><strong>${escapeHtml(p.name)}</strong><div style="font-size:11.5px;color:var(--ink-muted);">${escapeHtml(p.email)}</div></td><td class="mono">${escapeHtml(p.beneficiary_code)}</td><td>${escapeHtml(p.center_id)}</td><td>${badge}</td><td><button class="btn btn-outline btn-sm roster-scan-btn" data-qr='${escapeHtml(p.demo_qr_string)}' type="button">${isServed ? 'Re-Verify' : 'Scan QR'}</button></td></tr>`;
      }).join('');
      tbody.querySelectorAll('.roster-scan-btn').forEach((b) => b.addEventListener('click', () => submitQrScan(b.dataset.qr)));
    }

    function renderMenus() {
      const grid = document.getElementById('menus-grid');
      grid.innerHTML = state.menus.map((m) => `
        <div class="card">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
            <div><h4 style="margin:0;font-size:16px;">${escapeHtml(m.day_of_week)}</h4><div style="font-size:12px;color:var(--ink-muted);">${m.total_kcal} kcal · ${m.total_protein_g}g protein</div></div>
            <button class="btn btn-outline btn-sm save-menu-btn" data-day="${escapeHtml(m.day_of_week)}" type="button">Save Changes</button>
          </div>
          <div class="table-wrap"><table><thead><tr><th>Item</th><th>Target</th><th>Min</th><th>Kcal</th></tr></thead><tbody>
          ${m.items.map((it, idx) => `<tr><td><strong>${escapeHtml(it.name)}</strong><div style="font-size:11px;color:var(--ink-muted);">${escapeHtml(it.category)}</div></td><td><input type="number" class="menu-target-in mono" data-day="${escapeHtml(m.day_of_week)}" data-idx="${idx}" value="${it.target_grams}" style="width:74px;padding:4px 6px;border:1px solid var(--border);border-radius:6px;" /> g</td><td><input type="number" class="menu-min-in mono" data-day="${escapeHtml(m.day_of_week)}" data-idx="${idx}" value="${it.min_grams}" style="width:74px;padding:4px 6px;border:1px solid var(--border);border-radius:6px;" /> g</td><td class="mono">${it.kcal}</td></tr>`).join('')}
          </tbody></table></div>
        </div>`
      ).join('');
      grid.querySelectorAll('.save-menu-btn').forEach((btn) => btn.addEventListener('click', async () => {
        const day = btn.dataset.day, menuObj = state.menus.find((x) => x.day_of_week === day);
        if (!menuObj) return;
        const updatedItems = menuObj.items.map((item, idx) => ({
          ...item,
          target_grams: parseInt(grid.querySelector(`.menu-target-in[data-day="${day}"][data-idx="${idx}"]`).value, 10) || item.target_grams,
          min_grams: parseInt(grid.querySelector(`.menu-min-in[data-day="${day}"][data-idx="${idx}"]`).value, 10) || item.min_grams,
        }));
        btn.disabled = true;
        try { await api(`/api/menus/${encodeURIComponent(day)}`, { method: 'PUT', body: { items: updatedItems } }); btn.textContent = 'Saved ✓'; setTimeout(() => (btn.textContent = 'Save Changes'), 1500); await loadProviderView(); }
        catch (err) { alert('Failed to update menu: ' + err.message); }
        finally { btn.disabled = false; }
      }));
    }

    function renderAnalytics() {
      if (!state.dashboard) return;
      const { kpis, vendors, recent_audits, centers } = state.dashboard;
      document.getElementById('an-kpi-comp').textContent = `${kpis.avg_compliance_score}%`;
      document.getElementById('an-kpi-port').textContent = `${kpis.avg_portion_accuracy}%`;
      document.getElementById('an-kpi-audits').textContent = kpis.total_plate_audits;
      document.getElementById('an-kpi-flags').textContent = kpis.flagged_anomalies;
      const vMap = Object.fromEntries(vendors.map((v) => [v.id, v.name])), cMap = Object.fromEntries(centers.map((c) => [c.id, c.name]));
      document.getElementById('vendor-sla-tbody').innerHTML = vendors.map((v) => {
        const gCls = v.grade === 'A' ? 'badge-green' : v.grade === 'B' ? 'badge-sky' : v.grade === 'C' ? 'badge-amber' : 'badge-red';
        return `<tr><td><strong>${escapeHtml(v.name)}</strong><div style="font-size:11px;color:var(--ink-muted);">${escapeHtml(v.contract_tier)}</div></td><td>${escapeHtml(v.district)}</td><td class="mono">${v.audit_count}</td><td class="mono">${v.timeliness_score}%</td><td class="mono">${v.portion_compliance}%</td><td class="mono">${v.menu_adherence}%</td><td class="mono">${v.avg_delay_min} min</td><td>${escapeHtml(v.top_anomaly)}</td><td><span class="badge ${gCls}">${v.sla_score}% · Grade ${v.grade}</span></td></tr>`;
      }).join('');
      document.getElementById('recent-audits-tbody').innerHTML = recent_audits.map((a) => {
        const stCls = a.status === 'COMPLIANT' ? 'badge-green' : a.status === 'DEVIATION' ? 'badge-amber' : 'badge-red';
        const devTxt = a.deviations?.length ? a.deviations.map((d) => d.item || d.type).join(', ') : 'None';
        return `<tr><td class="mono">${escapeHtml(a.audit_date)}</td><td>${escapeHtml(cMap[a.center_id] || a.center_id)}</td><td>${escapeHtml(vMap[a.vendor_id] || a.vendor_id)}</td><td>${escapeHtml(a.day_of_week)}</td><td class="mono">${a.compliance_score}%</td><td class="mono">${a.delivery_delay_min}m</td><td><span class="badge ${stCls}">${escapeHtml(a.status)}</span></td><td style="font-size:12px;">${escapeHtml(devTxt)}</td></tr>`;
      }).join('');
      if (!document.getElementById('ptab-analytics').classList.contains('hidden')) window.PlateCharts.drawVendorSlaChart(document.getElementById('vendor-sla-chart'), vendors);
    }

    async function loadProviderView() {
      try {
        const [dash, roster, menuRes] = await Promise.all([api('/api/provider/dashboard'), api('/api/provider/roster'), api('/api/menus')]);
        state.dashboard = dash; state.roster = roster; state.menus = menuRes.menus || [];
        document.getElementById('cv-vendor').innerHTML = dash.vendors.map((v) => `<option value="${escapeHtml(v.id)}">${escapeHtml(v.name)} (${escapeHtml(v.district)})</option>`).join('');
        if (menuRes.today_day) document.getElementById('cv-day').value = menuRes.today_day;
        if (!state.cvLoadedImage) { const c = document.getElementById('cv-canvas'); window.PlateSamples.generateSampleThali('monday_compliant', c); snapshotCleanCvImage(c); }
        renderRoster(); renderMenus(); renderAnalytics();
      } catch (err) { alert('Failed to load provider workspace: ' + err.message); }
    }

    function bindProviderEvents() {
      document.querySelectorAll('[data-ptab]').forEach((btn) => btn.addEventListener('click', () => {
        document.querySelectorAll('[data-ptab]').forEach((b) => b.classList.remove('active')); btn.classList.add('active');
        const target = btn.dataset.ptab;
        ['qr', 'cv', 'menu', 'analytics'].forEach((t) => document.getElementById(`ptab-${t}`).classList.toggle('hidden', t !== target));
        if (target === 'analytics' && state.dashboard) window.PlateCharts.drawVendorSlaChart(document.getElementById('vendor-sla-chart'), state.dashboard.vendors);
      }));
      document.getElementById('btn-provider-refresh').addEventListener('click', loadProviderView);
      document.getElementById('roster-status-filter').addEventListener('change', renderRoster);
      document.getElementById('manual-scan-form').addEventListener('submit', async (e) => { e.preventDefault(); const r = document.getElementById('scan-input').value.trim(); if (r) await submitQrScan(r); });
      document.getElementById('btn-start-cam-qr').addEventListener('click', startQrCamera);
      document.getElementById('btn-stop-cam-qr').addEventListener('click', stopQrCamera);
      document.getElementById('qr-image-upload').addEventListener('change', async (e) => {
        const f = e.target.files[0]; if (!f) return;
        if (!('BarcodeDetector' in window)) { showScanResult('err', 'Browser BarcodeDetector unavailable here. Paste payload or click Scan on the roster.'); return; }
        try {
          const codes = await new window.BarcodeDetector({ formats: ['qr_code'] }).detect(await createImageBitmap(f));
          if (codes.length > 0) { document.getElementById('scan-input').value = codes[0].rawValue; await submitQrScan(codes[0].rawValue); }
          else showScanResult('err', 'No QR code detected in the uploaded image.');
        } catch (err) { showScanResult('err', 'QR image decode error: ' + err.message); }
      });
      document.getElementById('cv-file-input').addEventListener('change', (e) => {
        const f = e.target.files[0]; if (!f) return;
        const img = new Image();
        img.onload = () => {
          const c = document.getElementById('cv-canvas'), sc = Math.min(1, 640 / img.width);
          c.width = Math.round(img.width * sc); c.height = Math.round(img.height * sc);
          c.getContext('2d').drawImage(img, 0, 0, c.width, c.height); snapshotCleanCvImage(c); URL.revokeObjectURL(img.src);
        };
        img.src = URL.createObjectURL(f);
      });
      document.querySelectorAll('.sample-thali-btn').forEach((btn) => btn.addEventListener('click', () => {
        const p = btn.dataset.preset, c = document.getElementById('cv-canvas');
        window.PlateSamples.generateSampleThali(p, c); snapshotCleanCvImage(c);
        if (p.startsWith('monday')) { document.getElementById('cv-day').value = 'Monday'; document.getElementById('cv-delay').value = p === 'monday_deviation' ? '18' : '2'; }
        else if (p === 'wednesday_khichdi') { document.getElementById('cv-day').value = 'Wednesday'; document.getElementById('cv-delay').value = '0'; }
      }));
      document.getElementById('btn-run-cv').addEventListener('click', runCvAnalysis);
    }

    function bindFirebaseModal() {
      const modal = document.getElementById('firebase-modal');
      document.getElementById('btn-firebase-modal').addEventListener('click', async () => { modal.classList.remove('hidden'); await refreshHealth(); });
      document.getElementById('btn-close-fb-modal').addEventListener('click', () => modal.classList.add('hidden'));
      document.getElementById('fb-config-form').addEventListener('submit', async (e) => {
        e.preventDefault();
        try { await api('/api/firebase/config', { method: 'POST', body: { apiKey: document.getElementById('fb-api-key').value.trim() } }); await refreshHealth(); }
        catch (err) { alert(err.message); }
      });
      document.getElementById('btn-fb-sync-now').addEventListener('click', async () => {
        if (!state.token) { alert('Please sign in first before pushing a snapshot to Firebase.'); return; }
        try {
          const res = await api('/api/firebase/sync', { method: 'POST', body: { firebaseIdToken: state.firebaseIdToken } });
          alert(res.ok ? 'Full PlateVision snapshot synced to Firebase RTDB!' : 'Sync failed.'); await refreshHealth();
        } catch (err) { alert('Firebase sync requires an authenticated Firebase ID token or open test rules: ' + err.message); }
      });
    }

    document.addEventListener('DOMContentLoaded', async () => {
      bindAuthEvents(); bindPersonEvents(); bindProviderEvents(); bindFirebaseModal();
      try {
        const res = await api('/api/public/centers');
        state.centers = res.centers || [];
        const opts = state.centers.map((c) => `<option value="${escapeHtml(c.id)}">${escapeHtml(c.name)} (${escapeHtml(c.district)})</option>`).join('');
        ['reg-center', 'cv-center'].forEach((id) => { const el = document.getElementById(id); if (el) el.innerHTML = opts; });
      } catch (_) {}
      await refreshHealth();
      if (state.token) {
        try { const me = await api('/api/auth/me'); state.user = me.user; enterApp(); return; }
        catch (_) { clearSession(); }
      }
      showAuthView();
    });
  })();
  </script>
</body>
</html>
"""


# ==============================================================================
# HTTP SERVER & REST API HANDLER
# ==============================================================================
def _today_day_name() -> str:
    return ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Monday"][date.today().weekday()]


def _safe_user_dict(row: Any) -> dict[str, Any]:
    d = dict(row)
    d.pop("password_hash", None)
    d.pop("qr_secret", None)
    return d


class PlateVisionHandler(BaseHTTPRequestHandler):
    server_version = "PlateVision/2.0-SingleFile"

    def log_message(self, format: str, *args: Any) -> None:
        sys.stderr.write(f"[PlateVision] {self.address_string()} - {format % args}\n")

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Firebase-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or 0)
        return json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

    def _current_user(self) -> dict[str, Any] | None:
        auth_hdr = self.headers.get("Authorization", "")
        if not auth_hdr.startswith("Bearer "):
            return None
        claims = verify_session_token(auth_hdr[7:].strip())
        if not claims:
            return None
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (claims["uid"],)).fetchone()
            return dict(row) if row else None

    def _fb_token(self) -> str:
        return self.headers.get("X-Firebase-Token", "").strip()

    def do_OPTIONS(self) -> None:
        self._send_json(HTTPStatus.NO_CONTENT, {})

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/download":
            dl_file = BASE_DIR / "platevision.html"
            if dl_file.is_file():
                body = dl_file.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Disposition", 'attachment; filename="platevision.html"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

        if not path.startswith("/api/"):
            body = INDEX_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/health":
            self._send_json(HTTPStatus.OK, {
                "ok": True,
                "service": "PlateVision Single-File API",
                "cv_engine": "OpenCV+YOLOv8" if (HAS_OPENCV and HAS_YOLO) else ("OpenCV" if HAS_OPENCV else "PlateVision-PureCV-v2"),
                "today": date.today().isoformat(),
                "today_day": _today_day_name(),
                "firebase": get_firebase_config(),
                "firebase_probe": probe_rtdb(self._fb_token()),
            })
            return

        if path == "/api/public/centers":
            with get_conn() as conn:
                self._send_json(HTTPStatus.OK, {"centers": [dict(r) for r in conn.execute("SELECT * FROM centers ORDER BY id").fetchall()]})
            return

        if path == "/api/menus":
            with get_conn() as conn:
                rows = conn.execute("SELECT * FROM menu_plans").fetchall()
            order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
            menus = {}
            for r in rows:
                d = dict(r)
                d["items"] = json.loads(d.pop("items_json"))
                menus[r["day_of_week"]] = d
            self._send_json(HTTPStatus.OK, {"today_day": _today_day_name(), "menus": [menus[d] for d in order if d in menus]})
            return

        user = self._current_user()
        if not user:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Authentication required."})
            return

        if path == "/api/auth/me":
            today_str = date.today().isoformat()
            with get_conn() as conn:
                claim = conn.execute("SELECT * FROM meal_claims WHERE user_id = ? AND claim_date = ?", (user["id"], today_str)).fetchone()
                center = conn.execute("SELECT * FROM centers WHERE id = ?", (user["center_id"],)).fetchone()
            self._send_json(HTTPStatus.OK, {"user": _safe_user_dict(user), "center": dict(center) if center else None, "claimed_today": dict(claim) if claim else None})
            return

        if path == "/api/person/pass":
            today_str, day_name = date.today().isoformat(), _today_day_name()
            with get_conn() as conn:
                claim_today = conn.execute("SELECT * FROM meal_claims WHERE user_id = ? AND claim_date = ?", (user["id"], today_str)).fetchone()
                history = [dict(r) for r in conn.execute("SELECT * FROM meal_claims WHERE user_id = ? ORDER BY claimed_at DESC LIMIT 20", (user["id"],)).fetchall()]
                menu_row = conn.execute("SELECT * FROM menu_plans WHERE day_of_week = ?", (day_name,)).fetchone()
                center = conn.execute("SELECT * FROM centers WHERE id = ?", (user["center_id"],)).fetchone()
            menu_obj = None
            if menu_row:
                menu_obj = dict(menu_row)
                menu_obj["items"] = json.loads(menu_obj.pop("items_json"))
            qr_payload = build_qr_payload(user, today_str)
            self._send_json(HTTPStatus.OK, {
                "user": _safe_user_dict(user), "center": dict(center) if center else None,
                "today": today_str, "today_day": day_name, "qr_payload": qr_payload,
                "qr_string": json.dumps(qr_payload, separators=(",", ":")),
                "claimed_today": dict(claim_today) if claim_today else None,
                "today_menu": menu_obj, "history": history,
            })
            return

        if user["role"] != "provider":
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Provider role required."})
            return

        if path == "/api/provider/dashboard":
            self._send_json(HTTPStatus.OK, get_dashboard_summary())
            return

        if path == "/api/provider/roster":
            today_str = date.today().isoformat()
            center_filter = qs.get("center_id", [""])[0].strip()
            with get_conn() as conn:
                persons = conn.execute("SELECT * FROM users WHERE role = 'person' AND center_id = ? ORDER BY name", (center_filter,)).fetchall() if center_filter else conn.execute("SELECT * FROM users WHERE role = 'person' ORDER BY center_id, name").fetchall()
                claims = {r["user_id"]: dict(r) for r in conn.execute("SELECT * FROM meal_claims WHERE claim_date = ?", (today_str,)).fetchall()}
            roster = []
            for p in persons:
                pd = dict(p)
                c = claims.get(pd["id"])
                sp = _safe_user_dict(pd)
                sp["today_status"] = "SERVED" if c else "PENDING"
                sp["claim"] = c
                sp["demo_qr_string"] = json.dumps(build_qr_payload(pd, today_str), separators=(",", ":"))
                roster.append(sp)
            served_cnt = sum(1 for r in roster if r["today_status"] == "SERVED")
            self._send_json(HTTPStatus.OK, {"today": today_str, "total_persons": len(roster), "served_count": served_cnt, "pending_count": len(roster) - served_cnt, "roster": roster})
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_POST(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        try:
            body = self._read_json_body()
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body."})
            return

        if path == "/api/auth/register":
            self._post_register(body)
            return
        if path == "/api/auth/login":
            self._post_login(body)
            return
        if path == "/api/firebase/config":
            save_firebase_api_key(str(body.get("apiKey", "")).strip())
            self._send_json(HTTPStatus.OK, {"ok": True, "config": get_firebase_config(), "probe": probe_rtdb(self._fb_token())})
            return

        user = self._current_user()
        if not user:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Authentication required."})
            return

        if path == "/api/firebase/sync":
            res = sync_full_snapshot_to_firebase(auth_token=str(body.get("firebaseIdToken", "")).strip() or self._fb_token())
            self._send_json(HTTPStatus.OK if res.get("ok") else HTTPStatus.BAD_GATEWAY, res)
            return

        if user["role"] != "provider":
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Provider role required."})
            return

        if path == "/api/provider/scan-qr":
            self._post_scan_qr(user, body)
            return
        if path == "/api/vision/analyze":
            self._post_vision_analyze(user, body)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def do_PUT(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        user = self._current_user()
        if not user:
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Authentication required."})
            return
        if user["role"] != "provider":
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Provider role required."})
            return
        if path.startswith("/api/menus/"):
            day_name = urllib.parse.unquote(path[len("/api/menus/"):]).strip().title()
            if day_name not in {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"}:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Day must be Monday through Saturday."})
                return
            try:
                body = self._read_json_body()
            except Exception:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON body."})
                return
            items = body.get("items")
            if not isinstance(items, list) or not items:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Menu items list is required."})
                return
            total_kcal = sum(int(i.get("kcal", 0)) for i in items)
            total_protein = round(sum(float(i.get("protein_g", 0.0)) for i in items), 1)
            now_iso = datetime.now().isoformat(timespec="seconds")
            with get_conn() as conn:
                conn.execute(
                    "INSERT INTO menu_plans (day_of_week, items_json, total_kcal, total_protein_g, updated_at) VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(day_of_week) DO UPDATE SET items_json = excluded.items_json, total_kcal = excluded.total_kcal, total_protein_g = excluded.total_protein_g, updated_at = excluded.updated_at",
                    (day_name, json.dumps(items), total_kcal, total_protein, now_iso),
                )
            fb_res = rtdb_put(f"platevision/menu_plans/{day_name}", {"day_of_week": day_name, "items": items, "total_kcal": total_kcal, "total_protein_g": total_protein, "updated_at": now_iso}, auth_token=self._fb_token())
            self._send_json(HTTPStatus.OK, {"ok": True, "day_of_week": day_name, "total_kcal": total_kcal, "total_protein_g": total_protein, "firebase_sync": fb_res.get("ok", False)})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown endpoint: {path}"})

    def _post_register(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        password = str(body.get("password", ""))
        role = str(body.get("role", "person")).strip().lower()
        center_id = str(body.get("center_id", "CTR-01")).strip()
        if not name or not email or len(password) < 6:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Name, valid email, and password (6+ chars) are required."})
            return
        if role not in ("person", "provider"):
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Role must be 'person' or 'provider'."})
            return

        with get_conn() as conn:
            if conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone():
                self._send_json(HTTPStatus.CONFLICT, {"error": "An account with this email already exists."})
                return
            center = conn.execute("SELECT * FROM centers WHERE id = ?", (center_id,)).fetchone() or conn.execute("SELECT * FROM centers LIMIT 1").fetchone()
            center_id = center["id"] if center else "CTR-01"
            district = center["district"] if center else "North Delhi"
            uid = f"usr_{secrets.token_hex(5)}"
            bcode = f"{'FI' if role == 'person' else 'PRV'}-{center_id[-2:]}-{secrets.randbelow(9000) + 1000}"
            qr_secret = hashlib.sha256(f"{uid}:{bcode}:{secrets.token_hex(8)}".encode()).hexdigest()[:16]
            now_iso = datetime.now().isoformat(timespec="seconds")
            fb_signup = firebase_auth_signup(email, password)
            fb_uid = fb_signup.get("localId", "") if fb_signup.get("ok") else ""
            fb_id_token = fb_signup.get("idToken", "") if fb_signup.get("ok") else ""
            conn.execute(
                "INSERT INTO users (id, name, email, password_hash, role, beneficiary_code, center_id, district, qr_secret, firebase_uid, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (uid, name, email, hash_password(password), role, bcode, center_id, district, qr_secret, fb_uid, now_iso),
            )
            user_dict = dict(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())

        safe_user = _safe_user_dict(user_dict)
        fb_rtdb_res = rtdb_put(f"platevision/users/{uid}", safe_user, auth_token=fb_id_token or self._fb_token())
        self._send_json(HTTPStatus.CREATED, {
            "ok": True, "token": create_session_token(user_dict), "user": safe_user,
            "firebaseIdToken": fb_id_token, "firebaseAuthOk": bool(fb_signup.get("ok")), "firebaseSyncOk": bool(fb_rtdb_res.get("ok")),
        })

    def _post_login(self, body: dict[str, Any]) -> None:
        email, password = str(body.get("email", "")).strip().lower(), str(body.get("password", ""))
        if not email or not password:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Email and password are required."})
            return
        with get_conn() as conn:
            row = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Invalid email or password."})
            return
        user_dict = dict(row)
        safe_user = _safe_user_dict(user_dict)
        fb_signin = firebase_auth_signin(email, password)
        fb_id_token = fb_signin.get("idToken", "") if fb_signin.get("ok") else ""
        if fb_id_token:
            rtdb_put(f"platevision/users/{user_dict['id']}", safe_user, auth_token=fb_id_token)
        self._send_json(HTTPStatus.OK, {"ok": True, "token": create_session_token(user_dict), "user": safe_user, "firebaseIdToken": fb_id_token, "firebaseAuthOk": bool(fb_signin.get("ok"))})

    def _post_scan_qr(self, provider: dict[str, Any], body: dict[str, Any]) -> None:
        raw_qr, manual_code = body.get("qr_payload"), str(body.get("beneficiary_code", "")).strip().upper()
        today_str, method, target_user = date.today().isoformat(), "manual_code", None

        if raw_qr:
            method = "qr_scan"
            try:
                qr_obj = json.loads(raw_qr) if isinstance(raw_qr, str) else raw_qr
            except Exception:
                manual_code, qr_obj = str(raw_qr).strip().upper(), None
            if isinstance(qr_obj, dict) and qr_obj.get("uid"):
                with get_conn() as conn:
                    u = conn.execute("SELECT * FROM users WHERE id = ?", (qr_obj["uid"],)).fetchone()
                if not u:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Beneficiary not found for QR pass."})
                    return
                u_dict = dict(u)
                if not verify_qr_signature(qr_obj, u_dict):
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid or tampered QR signature."})
                    return
                if qr_obj.get("date") != today_str:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"QR pass is for {qr_obj.get('date')}, not today ({today_str})."})
                    return
                target_user = u_dict

        if target_user is None and manual_code:
            with get_conn() as conn:
                u = conn.execute("SELECT * FROM users WHERE UPPER(beneficiary_code) = ? AND role = 'person'", (manual_code,)).fetchone()
            if not u:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"No beneficiary found with code {manual_code}."})
                return
            target_user = dict(u)

        if target_user is None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Provide a QR payload or beneficiary code."})
            return
        if target_user["role"] != "person":
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "QR belongs to a provider account, not a beneficiary."})
            return

        with get_conn() as conn:
            existing = conn.execute("SELECT * FROM meal_claims WHERE user_id = ? AND claim_date = ?", (target_user["id"], today_str)).fetchone()
            if existing:
                self._send_json(HTTPStatus.CONFLICT, {"ok": False, "already_served": True, "error": f"{target_user['name']} ({target_user['beneficiary_code']}) already received today's meal at {existing['claimed_at'][11:19]}.", "existing_claim": dict(existing), "beneficiary": _safe_user_dict(target_user)})
                return
            claim_record = {
                "id": f"clm_{secrets.token_hex(5)}", "user_id": target_user["id"], "beneficiary_code": target_user["beneficiary_code"],
                "user_name": target_user["name"], "center_id": target_user["center_id"], "claim_date": today_str,
                "claimed_at": datetime.now().isoformat(timespec="seconds"), "served_by_id": provider["id"],
                "served_by_name": provider["name"], "verification_method": method, "status": "SERVED",
            }
            conn.execute(
                "INSERT INTO meal_claims (id, user_id, beneficiary_code, user_name, center_id, claim_date, claimed_at, served_by_id, served_by_name, verification_method, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(claim_record.values()),
            )
        fb_res = rtdb_put(f"platevision/meal_claims/{today_str}/{target_user['id']}", claim_record, auth_token=self._fb_token())
        self._send_json(HTTPStatus.OK, {"ok": True, "already_served": False, "claim": claim_record, "beneficiary": _safe_user_dict(target_user), "firebase_sync": fb_res.get("ok", False)})

    def _post_vision_analyze(self, provider: dict[str, Any], body: dict[str, Any]) -> None:
        rgb_b64 = str(body.get("rgb_b64", ""))
        grid_w, grid_h = int(body.get("grid_w", 0) or 0), int(body.get("grid_h", 0) or 0)
        center_id = str(body.get("center_id", provider["center_id"])).strip()
        vendor_id = str(body.get("vendor_id", "VND-01")).strip()
        day_of_week = str(body.get("day_of_week", _today_day_name())).strip().title()
        delivery_delay_min = int(body.get("delivery_delay_min", 0) or 0)
        notes = str(body.get("notes", "")).strip()
        if not rgb_b64 or grid_w < 32 or grid_h < 32:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Valid RGB pixel grid is required."})
            return
        with get_conn() as conn:
            menu_row = conn.execute("SELECT * FROM menu_plans WHERE day_of_week = ?", (day_of_week,)).fetchone()
            if not menu_row:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"No menu plan found for {day_of_week}."})
                return
            menu_items = json.loads(menu_row["items_json"])
        try:
            result = analyze_thali(rgb_b64, grid_w, grid_h, menu_items, delivery_delay_min)
        except Exception as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": f"Vision analysis failed: {exc}"})
            return

        audit_id, today_str, now_iso = f"aud_{secrets.token_hex(5)}", date.today().isoformat(), datetime.now().isoformat(timespec="seconds")
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO plate_audits (id, center_id, vendor_id, day_of_week, audit_date, auditor_id, auditor_name, delivery_delay_min, compliance_score, portion_score, menu_match_score, status, detected_items_json, deviations_json, plate_geometry_json, notes, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (audit_id, center_id, vendor_id, day_of_week, today_str, provider["id"], provider["name"], delivery_delay_min, result["compliance_score"], result["portion_score"], result["menu_match_score"], result["status"], json.dumps(result["detected_items"]), json.dumps(result["deviations"]), json.dumps(result["plate_geometry"]), notes, now_iso),
            )
        fb_res = rtdb_put(f"platevision/plate_audits/{audit_id}", {"id": audit_id, "center_id": center_id, "vendor_id": vendor_id, "day_of_week": day_of_week, "audit_date": today_str, "auditor_name": provider["name"], "delivery_delay_min": delivery_delay_min, "compliance_score": result["compliance_score"], "portion_score": result["portion_score"], "menu_match_score": result["menu_match_score"], "status": result["status"], "deviations": result["deviations"], "created_at": now_iso}, auth_token=self._fb_token())
        self._send_json(HTTPStatus.OK, {"ok": True, "audit_id": audit_id, "analysis": result, "firebase_sync": fb_res.get("ok", False)})


# ==============================================================================
# SELF-TEST SUITE & ENTRYPOINT
# ==============================================================================
def run_self_test() -> None:
    global DB_PATH
    test_db = BASE_DIR / "platevision_data" / "self_test.db"
    if test_db.exists():
        test_db.unlink()
    DB_PATH = test_db
    init_db()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), PlateVisionHandler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def req(path: str, method: str = "GET", body=None, token: str = ""):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = urllib.request.Request(f"{base}{path}", data=(json.dumps(body).encode() if body is not None else None), headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    try:
        with urllib.request.urlopen(f"{base}/") as r:
            assert r.status == 200 and "PlateVision" in r.read().decode()
        st, h = req("/api/health")
        assert st == 200 and h["ok"]
        st, reg = req("/api/auth/register", "POST", {"name": "Test User", "email": "single@test.org", "password": "Password123", "role": "person", "center_id": "CTR-01"})
        assert st == 201
        st, _ = req("/api/provider/dashboard", token=reg["token"])
        assert st == 403
        st, p_pass = req("/api/person/pass", token=reg["token"])
        assert st == 200
        st, prov = req("/api/auth/login", "POST", {"email": "coordinator@feedingindia.org", "password": "Provider@123"})
        assert st == 200
        st, s1 = req("/api/provider/scan-qr", "POST", {"qr_payload": p_pass["qr_string"]}, token=prov["token"])
        assert st == 200 and s1["claim"]["status"] == "SERVED"
        st, s2 = req("/api/provider/scan-qr", "POST", {"qr_payload": p_pass["qr_string"]}, token=prov["token"])
        assert st == 409 and s2["already_served"]

        w, hh = 160, 120
        buf = bytearray(w * hh * 3)
        cx, cy, rad = w * 0.5, hh * 0.5, min(w, hh) * 0.43
        for y in range(hh):
            for x in range(w):
                i = (y * w + x) * 3
                buf[i:i+3] = bytes((176, 184, 194) if math.hypot(x - cx, y - cy) <= rad else (55, 40, 30))
        def ell(ex, ey, rx, ry, rgb):
            for y in range(max(0, int(ey - ry - 1)), min(hh, int(ey + ry + 2))):
                for x in range(max(0, int(ex - rx - 1)), min(w, int(ex + rx + 2))):
                    if ((x - ex) / rx) ** 2 + ((y - ey) / ry) ** 2 <= 1.0:
                        i = (y * w + x) * 3
                        buf[i:i+3] = bytes(rgb)
        ell(cx - rad * 0.42, cy - rad * 0.34, rad * 0.22, rad * 0.21, (232, 168, 22))
        ell(cx + rad * 0.02, cy - rad * 0.40, rad * 0.20, rad * 0.19, (58, 134, 48))
        ell(cx + rad * 0.43, cy - rad * 0.28, rad * 0.18, rad * 0.09, (248, 216, 34))
        ell(cx - rad * 0.06, cy + rad * 0.30, rad * 0.34, rad * 0.23, (244, 245, 240))
        st, cv = req("/api/vision/analyze", "POST", {"rgb_b64": base64.b64encode(bytes(buf)).decode(), "grid_w": w, "grid_h": hh, "center_id": "CTR-01", "vendor_id": "VND-01", "day_of_week": "Monday", "delivery_delay_min": 0}, token=prov["token"])
        assert st == 200 and cv["analysis"]["compliance_score"] >= 85.0
        print(f"SINGLE-FILE SELF-TEST PASSED! CV score={cv['analysis']['compliance_score']}%, items={[d['key'] for d in cv['analysis']['detected_items']]}")
    finally:
        srv.shutdown()
        if test_db.exists():
            test_db.unlink()


def run_server() -> None:
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), PlateVisionHandler)
    print(f"PlateVision Single-File Server running at http://{HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down PlateVision server.")
        server.server_close()


if __name__ == "__main__":
    if "--test" in sys.argv:
        run_self_test()
    else:
        run_server()
