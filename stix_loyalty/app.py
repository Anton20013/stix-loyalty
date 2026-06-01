#!/usr/bin/env python3
"""Учебный прототип системы лояльности ресторана Stix.

Проект специально сделан без внешних зависимостей: сервер работает на
стандартной библиотеке Python, а данные хранятся в SQLite. Такой вариант удобно
показать на практике или защите: достаточно запустить один файл.
"""

from __future__ import annotations

import json
import hashlib
import html
import hmac
import os
import secrets
import sqlite3
import sys
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

try:
    import qrcode
    from qrcode.image.svg import SvgPathImage
except ImportError:  # QR для длинной публичной ссылки включается на хостинге через requirements.txt.
    qrcode = None
    SvgPathImage = None


BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("STIX_DB", BASE_DIR / "stix_loyalty.sqlite3"))
APP_HOST = os.environ.get("HOST", "0.0.0.0")
APP_PORT = int(os.environ.get("PORT", "8000"))

LEVELS = {
    "BRONZE": {"title": "Бронза", "threshold": 0, "multiplier": Decimal("1.00")},
    "SILVER": {"title": "Серебро", "threshold": 500, "multiplier": Decimal("1.10")},
    "GOLD": {"title": "Золото", "threshold": 1500, "multiplier": Decimal("1.20")},
    "PLATINUM": {"title": "Платина", "threshold": 3000, "multiplier": Decimal("1.35")},
}

ROLE_LABELS = {
    "administrator": "Администратор",
    "director": "Директор",
    "owner": "Владелец",
}

ROLE_PERMISSIONS = {
    "administrator": {
        "analytics:read",
        "clients:read",
        "clients:write",
        "client_lookup:read",
        "points:redeem",
        "qr:read",
        "transactions:read",
        "visits:write",
    },
    "director": {
        "analytics:read",
        "clients:read",
        "clients:write",
        "client_lookup:read",
        "points:redeem",
        "promotions:read",
        "promotions:write",
        "qr:read",
        "transactions:read",
        "visits:write",
    },
    "owner": {
        "analytics:read",
        "clients:read",
        "clients:write",
        "client_lookup:read",
        "points:redeem",
        "promotions:read",
        "promotions:write",
        "qr:read",
        "staff:read",
        "staff:write",
        "transactions:read",
        "visits:write",
    },
}

DEFAULT_STAFF = [
    ("admin", "admin123", "Администратор смены", "administrator"),
    ("director", "director123", "Директор ресторана", "director"),
    ("owner", "owner123", "Владелец Stix", "owner"),
]


class HTTPError(Exception):
    """Исключение для контролируемого HTTP-ответа с понятным статусом."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def connect() -> sqlite3.Connection:
    """Открывает соединение с БД и возвращает строки как dict-подобные объекты."""

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    """Создаёт таблицы и добавляет начальные настройки/акции для Stix."""

    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS clients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                phone TEXT NOT NULL UNIQUE,
                birth_date TEXT,
                qr_token TEXT NOT NULL UNIQUE,
                points_balance INTEGER NOT NULL DEFAULT 0,
                loyalty_level TEXT NOT NULL DEFAULT 'BRONZE',
                is_active INTEGER NOT NULL DEFAULT 1,
                personal_data_consent INTEGER NOT NULL DEFAULT 0,
                consent_version TEXT,
                consent_accepted_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS promotions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                promotion_type TEXT NOT NULL,
                starts_on TEXT NOT NULL,
                ends_on TEXT NOT NULL,
                weekdays TEXT NOT NULL,
                min_bill_amount NUMERIC NOT NULL DEFAULT 0,
                multiplier NUMERIC NOT NULL DEFAULT 1,
                fixed_bonus INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS visits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id INTEGER NOT NULL REFERENCES clients(id),
                bill_amount NUMERIC NOT NULL,
                waiter TEXT,
                table_number TEXT,
                points_awarded INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                client_id INTEGER NOT NULL REFERENCES clients(id),
                transaction_type TEXT NOT NULL,
                amount INTEGER NOT NULL,
                previous_balance INTEGER NOT NULL,
                new_balance INTEGER NOT NULL,
                description TEXT NOT NULL,
                visit_id INTEGER REFERENCES visits(id),
                promotion_id INTEGER REFERENCES promotions(id),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS staff_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                staff_user_id INTEGER NOT NULL REFERENCES staff_users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        ensure_client_consent_columns(conn)
        seed_settings(conn)
        seed_promotions(conn)
        seed_staff_users(conn)


def ensure_client_consent_columns(conn: sqlite3.Connection) -> None:
    """Добавляет поля согласия в старую БД без потери уже созданных клиентов."""

    columns = {row["name"] for row in conn.execute("PRAGMA table_info(clients)").fetchall()}
    migrations = {
        "personal_data_consent": "ALTER TABLE clients ADD COLUMN personal_data_consent INTEGER NOT NULL DEFAULT 0",
        "consent_version": "ALTER TABLE clients ADD COLUMN consent_version TEXT",
        "consent_accepted_at": "ALTER TABLE clients ADD COLUMN consent_accepted_at TEXT",
    }
    for column, sql in migrations.items():
        if column not in columns:
            conn.execute(sql)


def seed_settings(conn: sqlite3.Connection) -> None:
    defaults = {
        "points_step_rubles": "50",
        "min_redemption_points": "100",
        "birthday_bonus_points": "300",
    }
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            (key, value),
        )


def seed_promotions(conn: sqlite3.Connection) -> None:
    exists = conn.execute("SELECT COUNT(*) FROM promotions").fetchone()[0]
    if exists:
        return

    conn.execute(
        """
        INSERT INTO promotions
            (name, description, promotion_type, starts_on, ends_on, weekdays,
             min_bill_amount, multiplier, fixed_bonus, is_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            "Двойные баллы в выходные",
            "Для гостей Stix в субботу и воскресенье начисляется в два раза больше баллов.",
            "MULTIPLIER",
            "2026-01-01",
            "2026-12-31",
            "5,6",
            "0",
            "2",
            0,
        ),
    )


def seed_staff_users(conn: sqlite3.Connection) -> None:
    """Добавляет стартовые учётные записи для демонстрации ролей."""

    for username, password, full_name, role in DEFAULT_STAFF:
        conn.execute(
            """
            INSERT OR IGNORE INTO staff_users
                (username, password_hash, full_name, role, is_active, created_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (username, hash_password(password), full_name, role, now_iso()),
        )


def hash_password(password: str) -> str:
    """Хеширует пароль через PBKDF2, чтобы не хранить его в открытом виде."""

    salt = secrets.token_hex(16)
    iterations = 120_000
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${digest.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algorithm, raw_iterations, salt, expected = stored_hash.split("$", 3)
        if algorithm != "pbkdf2_sha256":
            return False
        iterations = int(raw_iterations)
    except ValueError:
        return False

    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("ascii"), iterations).hex()
    return hmac.compare_digest(actual, expected)


def staff_public(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data.pop("password_hash", None)
    data["role_label"] = ROLE_LABELS.get(data["role"], data["role"])
    data["permissions"] = sorted(ROLE_PERMISSIONS.get(data["role"], set()))
    return data


def login_staff(username: str, password: str) -> tuple[str, dict[str, Any]]:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM staff_users WHERE username = ? AND is_active = 1",
            (username.strip(),),
        ).fetchone()
        if not row or not verify_password(password, row["password_hash"]):
            raise HTTPError(401, "Неверный логин или пароль")

        token = secrets.token_urlsafe(32)
        expires_at = (datetime.now() + timedelta(hours=8)).replace(microsecond=0).isoformat()
        conn.execute(
            """
            INSERT INTO sessions (token, staff_user_id, expires_at, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (token, row["id"], expires_at, now_iso()),
        )
        return token, staff_public(row)


def logout_staff(token: str | None) -> None:
    if not token:
        return
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def find_staff_by_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    with connect() as conn:
        row = conn.execute(
            """
            SELECT u.*
            FROM sessions s
            JOIN staff_users u ON u.id = s.staff_user_id
            WHERE s.token = ?
              AND s.expires_at > ?
              AND u.is_active = 1
            """,
            (token, now_iso()),
        ).fetchone()
    return staff_public(row) if row else None


def list_staff_users() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM staff_users ORDER BY role DESC, username"
        ).fetchall()
    return [staff_public(row) for row in rows]


def create_staff_user(data: dict[str, Any]) -> dict[str, Any]:
    username = str(data.get("username", "")).strip()
    password = str(data.get("password", ""))
    full_name = str(data.get("full_name", "")).strip()
    role = str(data.get("role", "")).strip()

    if not username or not full_name or not password:
        raise ValueError("Заполните логин, ФИО и пароль сотрудника")
    if role not in ROLE_LABELS:
        raise ValueError("Укажите корректную роль сотрудника")
    if len(password) < 6:
        raise ValueError("Пароль должен быть не короче 6 символов")

    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO staff_users
                (username, password_hash, full_name, role, is_active, created_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (username, hash_password(password), full_name, role, now_iso()),
        )
        row = conn.execute("SELECT * FROM staff_users WHERE id = ?", (cur.lastrowid,)).fetchone()
    return staff_public(row)


def setting(conn: sqlite3.Connection, key: str, default: str = "0") -> str:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def parse_money(raw: Any) -> Decimal:
    try:
        value = Decimal(str(raw).replace(",", ".")).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ValueError("Сумма должна быть числом")
    if value <= 0:
        raise ValueError("Сумма должна быть больше нуля")
    return value


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row else None


def is_truthy(value: Any) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on", "да", "согласен"}


def normalize_phone(phone: str) -> str:
    digits = "".join(ch for ch in phone if ch.isdigit() or ch == "+")
    if len(digits) < 10:
        raise ValueError("Укажите корректный номер телефона")
    return digits


def make_qr_token() -> str:
    return uuid.uuid4().hex[:6].upper()


def make_qr_payload(client_id: int, qr_token: str) -> str:
    # Короткая строка помещается в QR версии 1-L, поэтому код остаётся компактным.
    return f"S:{client_id}:{qr_token}"


def client_public(row: sqlite3.Row) -> dict[str, Any]:
    client = dict(row)
    client["level_title"] = LEVELS[client["loyalty_level"]]["title"]
    client["qr_payload"] = make_qr_payload(client["id"], client["qr_token"])
    return client


def create_client(
    name: str,
    phone: str,
    birth_date: str | None = None,
    personal_data_consent: Any = False,
) -> dict[str, Any]:
    if not name.strip():
        raise ValueError("Укажите имя клиента")
    if not is_truthy(personal_data_consent):
        raise ValueError("Для регистрации необходимо согласие гостя на обработку персональных данных")

    normalized_phone = normalize_phone(phone)
    if birth_date:
        date.fromisoformat(birth_date)

    consent_at = now_iso()
    with connect() as conn:
        duplicate = conn.execute("SELECT id FROM clients WHERE phone = ?", (normalized_phone,)).fetchone()
        if duplicate:
            raise ValueError("Клиент с таким телефоном уже зарегистрирован")
        cur = conn.execute(
            """
            INSERT INTO clients
                (name, phone, birth_date, qr_token, points_balance, loyalty_level,
                 personal_data_consent, consent_version, consent_accepted_at, created_at)
            VALUES (?, ?, ?, ?, 0, 'BRONZE', 1, 'pdn-v1-2026-05-22', ?, ?)
            """,
            (name.strip(), normalized_phone, birth_date or None, make_qr_token(), consent_at, consent_at),
        )
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (cur.lastrowid,)).fetchone()
        return client_public(row)


def get_client_by_token(client_id: int, qr_token: str) -> sqlite3.Row:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM clients WHERE id = ? AND qr_token = ? AND is_active = 1",
            (client_id, qr_token),
        ).fetchone()
    if not row:
        raise HTTPError(404, "Карта лояльности не найдена")
    return row


def public_client_profile(client_id: int, qr_token: str) -> dict[str, Any]:
    client = client_public(get_client_by_token(client_id, qr_token))
    return {
        "id": client["id"],
        "name": client["name"],
        "phone": client["phone"],
        "points_balance": client["points_balance"],
        "loyalty_level": client["loyalty_level"],
        "level_title": client["level_title"],
        "qr_token": client["qr_token"],
        "qr_payload": client["qr_payload"],
    }


def get_client(client_id: int) -> sqlite3.Row:
    with connect() as conn:
        row = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
    if not row:
        raise ValueError("Клиент не найден")
    return row


def find_client_by_qr(payload: str) -> sqlite3.Row:
    try:
        prefix, raw_id, token = payload.strip().split(":")
        client_id = int(raw_id)
    except ValueError:
        raise ValueError("QR-код имеет неверный формат")

    if prefix != "S":
        raise ValueError("QR-код не относится к системе Stix")

    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM clients WHERE id = ? AND qr_token = ? AND is_active = 1",
            (client_id, token),
        ).fetchone()
    if not row:
        raise ValueError("QR-код не найден или клиент заблокирован")
    return row


def level_for_balance(balance: int) -> str:
    selected = "BRONZE"
    for code, params in LEVELS.items():
        if balance >= params["threshold"]:
            selected = code
    return selected


def list_active_promotions(conn: sqlite3.Connection, target_date: date, bill_amount: Decimal) -> list[sqlite3.Row]:
    weekday = str(target_date.weekday())
    rows = conn.execute(
        """
        SELECT * FROM promotions
        WHERE is_active = 1
          AND starts_on <= ?
          AND ends_on >= ?
          AND CAST(min_bill_amount AS NUMERIC) <= ?
        ORDER BY id
        """,
        (target_date.isoformat(), target_date.isoformat(), str(bill_amount)),
    ).fetchall()
    return [row for row in rows if weekday in row["weekdays"].split(",")]


def birthday_bonus_available(
    conn: sqlite3.Connection,
    client: sqlite3.Row,
    target_date: date,
) -> bool:
    if not client["birth_date"]:
        return False

    birthday = date.fromisoformat(client["birth_date"])
    if (birthday.month, birthday.day) != (target_date.month, target_date.day):
        return False

    # Бонус за день рождения начисляется не чаще одного раза в календарный год.
    start = f"{target_date.year}-01-01T00:00:00"
    end = f"{target_date.year}-12-31T23:59:59"
    exists = conn.execute(
        """
        SELECT COUNT(*) FROM transactions
        WHERE client_id = ?
          AND transaction_type = 'ACCRUAL'
          AND description LIKE '%день рождения%'
          AND created_at BETWEEN ? AND ?
        """,
        (client["id"], start, end),
    ).fetchone()[0]
    return exists == 0


def calculate_points(
    conn: sqlite3.Connection,
    client: sqlite3.Row,
    bill_amount: Decimal,
    target_date: date | None = None,
) -> tuple[int, str, int | None]:
    """Возвращает количество баллов, описание начисления и id применённой акции.

    В Stix используется простое правило: 1 балл за каждые 50 рублей. Дальше
    базовое значение умножается на коэффициент уровня клиента и активной акции.
    """

    target_date = target_date or date.today()
    step = Decimal(setting(conn, "points_step_rubles", "50"))
    base_points = int((bill_amount / step).to_integral_value(rounding=ROUND_DOWN))
    level_multiplier = LEVELS[client["loyalty_level"]]["multiplier"]
    promo_multiplier = Decimal("1")
    fixed_bonus = 0
    promotion_id = None
    descriptions = [f"Базовое начисление: {base_points} балл(ов)"]

    for promo in list_active_promotions(conn, target_date, bill_amount):
        promotion_id = promo["id"]
        if promo["promotion_type"] == "MULTIPLIER":
            promo_multiplier *= Decimal(str(promo["multiplier"]))
            descriptions.append(f"акция «{promo['name']}» x{promo['multiplier']}")
        elif promo["promotion_type"] == "FIXED_BONUS":
            fixed_bonus += int(promo["fixed_bonus"])
            descriptions.append(f"акция «{promo['name']}» +{promo['fixed_bonus']}")

    if birthday_bonus_available(conn, client, target_date):
        bonus = int(setting(conn, "birthday_bonus_points", "300"))
        fixed_bonus += bonus
        descriptions.append(f"бонус за день рождения +{bonus}")

    total = int(Decimal(base_points) * level_multiplier * promo_multiplier) + fixed_bonus
    return max(total, 0), "; ".join(descriptions), promotion_id


def create_visit(
    client_id: int,
    bill_amount: Any,
    waiter: str = "",
    table_number: str = "",
    visit_date: date | None = None,
) -> dict[str, Any]:
    amount = parse_money(bill_amount)

    with connect() as conn:
        client = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        if not client or not client["is_active"]:
            raise ValueError("Активный клиент не найден")

        points, description, promotion_id = calculate_points(conn, client, amount, visit_date)
        previous_balance = int(client["points_balance"])
        new_balance = previous_balance + points
        new_level = level_for_balance(new_balance)
        created_at = now_iso()

        cur = conn.execute(
            """
            INSERT INTO visits
                (client_id, bill_amount, waiter, table_number, points_awarded, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (client_id, str(amount), waiter.strip(), table_number.strip(), points, created_at),
        )
        visit_id = cur.lastrowid
        conn.execute(
            """
            INSERT INTO transactions
                (client_id, transaction_type, amount, previous_balance, new_balance,
                 description, visit_id, promotion_id, created_at)
            VALUES (?, 'ACCRUAL', ?, ?, ?, ?, ?, ?, ?)
            """,
            (client_id, points, previous_balance, new_balance, description, visit_id, promotion_id, created_at),
        )
        conn.execute(
            "UPDATE clients SET points_balance = ?, loyalty_level = ? WHERE id = ?",
            (new_balance, new_level, client_id),
        )
        row = conn.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
        updated_client = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()

    return {
        "visit": dict(row),
        "client": client_public(updated_client),
        "description": description,
    }


def create_visit_by_qr(payload: str, bill_amount: Any, waiter: str = "", table_number: str = "") -> dict[str, Any]:
    client = find_client_by_qr(payload)
    return create_visit(client["id"], bill_amount, waiter, table_number)


def redeem_points(client_id: int, points: Any, description: str = "Списание при оплате счёта") -> dict[str, Any]:
    try:
        amount = int(points)
    except (TypeError, ValueError):
        raise ValueError("Количество баллов должно быть целым числом")

    with connect() as conn:
        min_redemption = int(setting(conn, "min_redemption_points", "100"))
        client = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        if not client:
            raise ValueError("Клиент не найден")
        if amount < min_redemption:
            raise ValueError(f"Минимальное списание: {min_redemption} баллов")
        if amount > client["points_balance"]:
            raise ValueError("Недостаточно баллов для списания")

        previous_balance = int(client["points_balance"])
        new_balance = previous_balance - amount
        new_level = level_for_balance(new_balance)
        conn.execute(
            """
            INSERT INTO transactions
                (client_id, transaction_type, amount, previous_balance, new_balance,
                 description, created_at)
            VALUES (?, 'REDEMPTION', ?, ?, ?, ?, ?)
            """,
            (client_id, amount, previous_balance, new_balance, description.strip(), now_iso()),
        )
        conn.execute(
            "UPDATE clients SET points_balance = ?, loyalty_level = ? WHERE id = ?",
            (new_balance, new_level, client_id),
        )
        updated = conn.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        return client_public(updated)


def analytics() -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS clients,
                COALESCE(SUM(points_balance), 0) AS active_points
            FROM clients
            """
        ).fetchone()
        visits = conn.execute(
            """
            SELECT
                COUNT(*) AS visits,
                COALESCE(SUM(CAST(bill_amount AS NUMERIC)), 0) AS revenue,
                COALESCE(SUM(points_awarded), 0) AS points_awarded
            FROM visits
            """
        ).fetchone()
        redemptions = conn.execute(
            """
            SELECT COALESCE(SUM(amount), 0) AS redeemed
            FROM transactions
            WHERE transaction_type = 'REDEMPTION'
            """
        ).fetchone()
        levels = conn.execute(
            """
            SELECT loyalty_level, COUNT(*) AS amount
            FROM clients
            GROUP BY loyalty_level
            """
        ).fetchall()
    return {
        **dict(row),
        **dict(visits),
        **dict(redemptions),
        "levels": [dict(item) for item in levels],
    }


def list_clients() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM clients ORDER BY id DESC").fetchall()
    return [client_public(row) for row in rows]


def list_transactions(client_id: int | None = None) -> list[dict[str, Any]]:
    query = """
        SELECT t.*, c.name AS client_name, c.phone AS client_phone
        FROM transactions t
        JOIN clients c ON c.id = t.client_id
    """
    params: tuple[Any, ...] = ()
    if client_id:
        query += " WHERE t.client_id = ?"
        params = (client_id,)
    query += " ORDER BY t.id DESC LIMIT 100"

    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def list_promotions() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM promotions ORDER BY id DESC").fetchall()
    return [dict(row) for row in rows]


def upsert_promotion(data: dict[str, Any]) -> dict[str, Any]:
    required = ["name", "description", "promotion_type", "starts_on", "ends_on", "weekdays"]
    for key in required:
        if not str(data.get(key, "")).strip():
            raise ValueError(f"Поле {key} обязательно")

    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO promotions
                (name, description, promotion_type, starts_on, ends_on, weekdays,
                 min_bill_amount, multiplier, fixed_bonus, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["name"].strip(),
                data["description"].strip(),
                data["promotion_type"],
                data["starts_on"],
                data["ends_on"],
                data["weekdays"],
                str(data.get("min_bill_amount", "0")),
                str(data.get("multiplier", "1")),
                int(data.get("fixed_bonus", 0) or 0),
                1 if data.get("is_active", True) else 0,
            ),
        )
        row = conn.execute("SELECT * FROM promotions WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


def find_client_by_phone(phone: str) -> dict[str, Any]:
    normalized = normalize_phone(phone)
    with connect() as conn:
        row = conn.execute("SELECT * FROM clients WHERE phone = ?", (normalized,)).fetchone()
    if not row:
        raise ValueError("Клиент с таким телефоном не найден")
    return client_public(row)


def qr_svg(payload: str, scale: int = 8) -> str:
    """Строит настоящий QR-код версии 1-L в виде SVG.

    Реализована минимальная часть стандарта: byte mode, версия 1, уровень
    коррекции L и маска 0. Для учебного прототипа этого достаточно, потому что
    payload намеренно короткий: например ``S:1:ABC123``.
    """

    matrix = build_qr_matrix(payload)
    quiet = 4
    size = len(matrix) + quiet * 2
    rects = []
    for y, row in enumerate(matrix):
        for x, enabled in enumerate(row):
            if enabled:
                rects.append(
                    f'<rect x="{(x + quiet) * scale}" y="{(y + quiet) * scale}" '
                    f'width="{scale}" height="{scale}"/>'
                )
    px = size * scale
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {px} {px}" '
        f'width="{px}" height="{px}" role="img" aria-label="QR Stix">'
        f'<rect width="{px}" height="{px}" fill="#fff"/>'
        f'<g fill="#111827">{"".join(rects)}</g></svg>'
    )


def long_qr_svg(payload: str) -> str:
    """Создаёт QR-код для длинной ссылки, например публичного URL /guest."""

    if qrcode is None or SvgPathImage is None:
        raise HTTPError(503, "Для QR публичной ссылки установите зависимости из requirements.txt")
    img = qrcode.make(payload, image_factory=SvgPathImage, box_size=10, border=4)
    raw = img.to_string(encoding="unicode")
    return raw.replace("<svg ", '<svg role="img" aria-label="QR Stix guest registration" ', 1)


def build_qr_matrix(payload: str) -> list[list[bool]]:
    raw = payload.encode("ascii")
    if len(raw) > 17:
        raise ValueError("QR payload слишком длинный для версии 1-L")

    data = qr_data_codewords(raw)
    ecc = reed_solomon_remainder(data, reed_solomon_divisor(7))
    bits = []
    for codeword in data + ecc:
        bits.extend((codeword >> shift) & 1 for shift in range(7, -1, -1))

    size = 21
    matrix: list[list[bool | None]] = [[None for _ in range(size)] for _ in range(size)]
    reserved = [[False for _ in range(size)] for _ in range(size)]

    def set_module(x: int, y: int, value: bool, reserve: bool = True) -> None:
        if 0 <= x < size and 0 <= y < size:
            matrix[y][x] = value
            reserved[y][x] = reserve

    def add_finder(left: int, top: int) -> None:
        for y in range(-1, 8):
            for x in range(-1, 8):
                xx, yy = left + x, top + y
                if not (0 <= xx < size and 0 <= yy < size):
                    continue
                if 0 <= x <= 6 and 0 <= y <= 6:
                    black = x in (0, 6) or y in (0, 6) or (2 <= x <= 4 and 2 <= y <= 4)
                    set_module(xx, yy, black)
                else:
                    set_module(xx, yy, False)

    add_finder(0, 0)
    add_finder(size - 7, 0)
    add_finder(0, size - 7)

    for i in range(8, size - 8):
        set_module(i, 6, i % 2 == 0)
        set_module(6, i, i % 2 == 0)

    set_module(8, 13, True)

    # Резервируем позиции под format information, чтобы поток данных туда не попал.
    for i in range(9):
        if i != 6:
            set_module(8, i, False)
            set_module(i, 8, False)
    for i in range(8):
        set_module(size - 1 - i, 8, False)
        set_module(8, size - 1 - i, False)

    bit_index = 0
    upward = True
    x = size - 1
    while x > 0:
        if x == 6:
            x -= 1
        for offset in range(size):
            y = size - 1 - offset if upward else offset
            for xx in (x, x - 1):
                if reserved[y][xx]:
                    continue
                bit = bits[bit_index] if bit_index < len(bits) else 0
                bit_index += 1
                # Маска 0: инверсия модулей, где сумма координат чётная.
                if (xx + y) % 2 == 0:
                    bit ^= 1
                set_module(xx, y, bool(bit), reserve=False)
        upward = not upward
        x -= 2

    add_format_bits(matrix, reserved)
    return [[bool(cell) for cell in row] for row in matrix]


def qr_data_codewords(raw: bytes) -> list[int]:
    bits = [0, 1, 0, 0]  # byte mode
    bits.extend((len(raw) >> shift) & 1 for shift in range(7, -1, -1))
    for byte in raw:
        bits.extend((byte >> shift) & 1 for shift in range(7, -1, -1))

    capacity = 19 * 8
    bits.extend([0] * min(4, capacity - len(bits)))
    while len(bits) % 8:
        bits.append(0)

    codewords = [
        sum(bits[i + shift] << (7 - shift) for shift in range(8))
        for i in range(0, len(bits), 8)
    ]
    pads = [0xEC, 0x11]
    pad_index = 0
    while len(codewords) < 19:
        codewords.append(pads[pad_index % 2])
        pad_index += 1
    return codewords


def add_format_bits(matrix: list[list[bool | None]], reserved: list[list[bool]]) -> None:
    size = len(matrix)
    bits = 0x77C4  # EC level L, mask 0, уже с BCH-кодом и XOR-маской формата.

    def bit(i: int) -> bool:
        return ((bits >> i) & 1) == 1

    def set_format(x: int, y: int, value: bool) -> None:
        matrix[y][x] = value
        reserved[y][x] = True

    for i in range(6):
        set_format(8, i, bit(i))
    set_format(8, 7, bit(6))
    set_format(8, 8, bit(7))
    set_format(7, 8, bit(8))
    for i in range(9, 15):
        set_format(14 - i, 8, bit(i))

    for i in range(8):
        set_format(size - 1 - i, 8, bit(i))
    for i in range(8, 15):
        set_format(8, size - 15 + i, bit(i))
    set_format(8, size - 8, True)


def reed_solomon_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = gf_multiply(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = gf_multiply(root, 0x02)
    return result


def reed_solomon_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= gf_multiply(coef, factor)
    return result


def gf_multiply(x: int, y: int) -> int:
    if x == 0 or y == 0:
        return 0
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


class LoyaltyHandler(BaseHTTPRequestHandler):
    server_version = "StixLoyalty/1.0"

    def do_GET(self) -> None:
        try:
            parsed = urlparse(self.path)
            if parsed.path == "/":
                self.send_file(BASE_DIR / "static" / "index.html", "text/html; charset=utf-8")
            elif parsed.path == "/guest":
                self.send_file(BASE_DIR / "static" / "guest.html", "text/html; charset=utf-8")
            elif parsed.path == "/guest-qr":
                self.send_text(self.guest_qr_page(), "text/html; charset=utf-8")
            elif parsed.path == "/guest-qr.svg":
                self.send_text(long_qr_svg(self.public_url("/guest")), "image/svg+xml")
            elif parsed.path.startswith("/static/"):
                self.serve_static(parsed.path)
            elif parsed.path.startswith("/api/public/qr/"):
                query = parse_qs(parsed.query)
                client_id = int(parsed.path.rsplit("/", 1)[1].removesuffix(".svg"))
                token = query.get("token", [""])[0]
                client = get_client_by_token(client_id, token)
                self.send_text(qr_svg(make_qr_payload(client["id"], client["qr_token"])), "image/svg+xml")
            elif parsed.path == "/api/public/profile":
                query = parse_qs(parsed.query)
                self.send_json(
                    public_client_profile(
                        int(query.get("client_id", ["0"])[0]),
                        query.get("token", [""])[0],
                    )
                )
            elif parsed.path.startswith("/api/qr/"):
                self.require_permission("qr:read")
                client_id = int(parsed.path.rsplit("/", 1)[1].removesuffix(".svg"))
                client = get_client(client_id)
                self.send_text(qr_svg(make_qr_payload(client["id"], client["qr_token"])), "image/svg+xml")
            elif parsed.path == "/api/health":
                self.send_json({"status": "ok", "service": "Stix Loyalty"})
            elif parsed.path == "/api/auth/me":
                user = self.current_user()
                if not user:
                    raise HTTPError(401, "Требуется вход в систему")
                self.send_json(user)
            elif parsed.path == "/api/clients":
                self.require_permission("clients:read")
                self.send_json(list_clients())
            elif parsed.path == "/api/client":
                self.require_permission("client_lookup:read")
                phone = parse_qs(parsed.query).get("phone", [""])[0]
                self.send_json(find_client_by_phone(phone))
            elif parsed.path == "/api/transactions":
                self.require_permission("transactions:read")
                raw_client_id = parse_qs(parsed.query).get("client_id", [None])[0]
                self.send_json(list_transactions(int(raw_client_id)) if raw_client_id else list_transactions())
            elif parsed.path == "/api/promotions":
                self.require_permission("promotions:read")
                self.send_json(list_promotions())
            elif parsed.path == "/api/analytics":
                self.require_permission("analytics:read")
                self.send_json(analytics())
            elif parsed.path == "/api/staff":
                self.require_permission("staff:read")
                self.send_json(list_staff_users())
            else:
                self.send_error(404, "Not found")
        except HTTPError as exc:
            self.send_json({"error": str(exc)}, status=exc.status)
        except Exception as exc:  # noqa: BLE001 - HTTP handler должен вернуть ошибку клиенту.
            self.send_json({"error": str(exc)}, status=400)

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            data = self.read_json()
            if parsed.path == "/api/auth/login":
                token, user = login_staff(data.get("username", ""), data.get("password", ""))
                self.send_json(
                    {"user": user},
                    headers={
                        "Set-Cookie": (
                            f"stix_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={8 * 60 * 60}"
                        )
                    },
                )
            elif parsed.path == "/api/auth/logout":
                logout_staff(self.cookie_value("stix_session"))
                self.send_json(
                    {"ok": True},
                    headers={"Set-Cookie": "stix_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
                )
            elif parsed.path == "/api/public/register":
                client = create_client(
                    data.get("name", ""),
                    data.get("phone", ""),
                    data.get("birth_date"),
                    data.get("personal_data_consent"),
                )
                self.send_json(
                    public_client_profile(
                        client["id"],
                        client["qr_token"],
                    )
                )
            elif parsed.path == "/api/clients":
                self.require_permission("clients:write")
                self.send_json(
                    create_client(
                        data.get("name", ""),
                        data.get("phone", ""),
                        data.get("birth_date"),
                        data.get("personal_data_consent"),
                    )
                )
            elif parsed.path == "/api/visits":
                self.require_permission("visits:write")
                if data.get("qr_payload"):
                    result = create_visit_by_qr(
                        data["qr_payload"],
                        data.get("bill_amount"),
                        data.get("waiter", ""),
                        data.get("table_number", ""),
                    )
                else:
                    result = create_visit(
                        int(data.get("client_id")),
                        data.get("bill_amount"),
                        data.get("waiter", ""),
                        data.get("table_number", ""),
                    )
                self.send_json(result)
            elif parsed.path == "/api/redeem":
                self.require_permission("points:redeem")
                self.send_json(
                    redeem_points(
                        int(data.get("client_id")),
                        data.get("points"),
                        data.get("description", "Списание при оплате счёта"),
                    )
                )
            elif parsed.path == "/api/promotions":
                self.require_permission("promotions:write")
                self.send_json(upsert_promotion(data))
            elif parsed.path == "/api/staff":
                self.require_permission("staff:write")
                self.send_json(create_staff_user(data))
            else:
                self.send_error(404, "Not found")
        except HTTPError as exc:
            self.send_json({"error": str(exc)}, status=exc.status)
        except Exception as exc:  # noqa: BLE001
            self.send_json({"error": str(exc)}, status=400)

    def cookie_value(self, name: str) -> str | None:
        cookie_header = self.headers.get("Cookie", "")
        for part in cookie_header.split(";"):
            if "=" not in part:
                continue
            key, value = part.strip().split("=", 1)
            if key == name:
                return value
        return None

    def current_user(self) -> dict[str, Any] | None:
        if not hasattr(self, "_current_user"):
            self._current_user = find_staff_by_session(self.cookie_value("stix_session"))
        return self._current_user

    def require_permission(self, permission: str) -> dict[str, Any]:
        user = self.current_user()
        if not user:
            raise HTTPError(401, "Требуется вход в систему")
        if permission not in user["permissions"]:
            raise HTTPError(403, "Недостаточно прав для выполнения операции")
        return user

    def public_url(self, path: str) -> str:
        configured = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
        if configured:
            return f"{configured}{path}"
        proto = self.headers.get("X-Forwarded-Proto") or ("https" if self.headers.get("X-Forwarded-SSL") == "on" else "http")
        host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host") or f"127.0.0.1:{APP_PORT}"
        return f"{proto}://{host}{path}"

    def guest_qr_page(self) -> str:
        guest_url = self.public_url("/guest")
        escaped_url = html.escape(guest_url)
        fallback_url = f"https://api.qrserver.com/v1/create-qr-code/?size=360x360&data={quote(guest_url, safe='')}"
        qr_src = "/guest-qr.svg" if qrcode is not None else fallback_url
        return f"""<!doctype html>
<html lang="ru">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>QR регистрации гостя Stix</title>
    <link rel="stylesheet" href="/static/styles.css" />
  </head>
  <body class="guest-body">
    <main class="guest-layout qr-demo">
      <section class="guest-hero">
        <p class="kicker">Brasserie Stix</p>
        <h1>Регистрация гостя по QR-коду</h1>
        <p>Покажите этот экран комиссии. После сканирования телефон откроет форму регистрации гостя.</p>
      </section>
      <section class="panel guest-card qr-panel">
        <img class="demo-qr" src="{qr_src}" alt="QR-код для регистрации гостя Stix" />
        <p class="muted">Адрес регистрации:</p>
        <p><a class="guest-link" href="/guest">{escaped_url}</a></p>
      </section>
    </main>
  </body>
</html>"""

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        if "application/x-www-form-urlencoded" in self.headers.get("Content-Type", ""):
            return {key: values[0] for key, values in parse_qs(raw).items()}
        return json.loads(raw)

    def serve_static(self, path: str) -> None:
        file_name = path.removeprefix("/static/")
        static_path = (BASE_DIR / "static" / file_name).resolve()
        if BASE_DIR / "static" not in static_path.parents:
            self.send_error(403)
            return
        content_type = "text/plain"
        if static_path.suffix == ".css":
            content_type = "text/css; charset=utf-8"
        elif static_path.suffix == ".js":
            content_type = "application/javascript; charset=utf-8"
        elif static_path.suffix == ".html":
            content_type = "text/html; charset=utf-8"
        self.send_file(static_path, content_type)

    def send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self.send_error(404)
            return
        content = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def send_text(self, text: str, content_type: str) -> None:
        content = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, data: Any, status: int = 200, headers: dict[str, str] | None = None) -> None:
        content = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))


def main() -> None:
    init_db()
    server = ThreadingHTTPServer((APP_HOST, APP_PORT), LoyaltyHandler)
    shown_host = "127.0.0.1" if APP_HOST == "0.0.0.0" else APP_HOST
    print(f"Stix Loyalty запущен: http://{shown_host}:{APP_PORT}")
    print(f"QR для регистрации гостя: http://{shown_host}:{APP_PORT}/guest-qr")
    print(f"База данных: {DB_PATH}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен")


if __name__ == "__main__":
    main()
