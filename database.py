from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

ALLOWED_SIZES = ['34', '35', '36', '37', '38', '39']
FULL_SHEET_DEFAULT = {
    '34': 5,
    '35': 10,
    '36': 15,
    '37': 20,
    '38': 15,
    '39': 10,
}
COLOR_FINISH_MAP = {
    'Preto': [
        {'value': 'Napa', 'label': 'Preto Napa'},
        {'value': 'Verniz', 'label': 'Preto Verniz'},
        {'value': 'Croco', 'label': 'Preto Croco'},
    ],
    'Branco': [
        {'value': 'Napa', 'label': 'Branco Napa'},
        {'value': 'Verniz', 'label': 'Branco Verniz'},
    ],
    'Nude': [
        {'value': 'Napa', 'label': 'Nude Napa'},
        {'value': 'Verniz', 'label': 'Nude Verniz'},
        {'value': 'Croco', 'label': 'Nude Croco'},
    ],
    'Marrom': [
        {'value': '', 'label': 'Marrom'},
        {'value': 'Croco', 'label': 'Marrom Croco'},
    ],
    'Prata': [],
    'Ouro': [
        {'value': '', 'label': 'Ouro'},
        {'value': 'Croco', 'label': 'Ouro Croco'},
    ],
    'Rose': [],
}
DEFAULT_REFERENCES = ['MC-1001', 'MC-1002', 'MC-1003', 'MC-1004']
ROLE_TO_MODULE = {
    'viewer': 'stock',
    'stock': 'stock',
    'production': 'production',
    'integration': 'integration',
    'admin': 'stock',
}

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / 'data'
LOG_DIR = DATA_DIR / 'logs'
DB_PATH = DATA_DIR / 'michelle_calcados.db'
AUTH_EXAMPLE_PATH = BASE_DIR / 'auth_config.example.json'
AUTH_PATH = DATA_DIR / 'auth_config.json'


DEFAULT_AUTH_PAYLOAD = {
    'users': [
        {'username': 'estoque', 'password': 'deuse7', 'role': 'viewer', 'display_name': 'Módulo Estoque'},
        {'username': 'producao', 'password': 'victor2206', 'role': 'production', 'display_name': 'Módulo Produção / Entrada'},
        {'username': 'upseller', 'password': 'ato0b3m8', 'role': 'integration', 'display_name': 'Módulo UpSeller / Saída'},
    ],
    'admin_mode': {
        'password': 'V220602c',
    },
}


STATUS_DEFAULT = {
    'state': 'idle',
    'message': 'Aguardando primeira sincronização.',
    'connected': False,
    'scanned_at': '',
    'source_name': 'UpSeller',
    'imported_files': 0,
    'imported_records': 0,
    'duplicated_records': 0,
    'reversed_records': 0,
    'skipped_records': 0,
    'error_count': 0,
    'errors': [],
}


def ensure_data_dir():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def _read_json_file(file_path, default_payload):
    path = Path(file_path)
    if not path.exists():
        return default_payload
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return default_payload


def ensure_auth_config_file():
    ensure_data_dir()
    if AUTH_PATH.exists():
        return AUTH_PATH
    if AUTH_EXAMPLE_PATH.exists():
        shutil.copyfile(AUTH_EXAMPLE_PATH, AUTH_PATH)
    else:
        AUTH_PATH.write_text(json.dumps(DEFAULT_AUTH_PAYLOAD, ensure_ascii=False, indent=2), encoding='utf-8')
    return AUTH_PATH


def _ensure_string(value):
    return str(value or '').strip()


def hash_password(password, iterations=260000, salt_hex=None):
    password = _ensure_string(password)
    if not password:
        raise ValueError('A senha não pode ser vazia.')
    salt_hex = salt_hex or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt_hex), int(iterations)).hex()
    return f'pbkdf2_sha256${int(iterations)}${salt_hex}${digest}'


def looks_like_password_hash(value):
    return _ensure_string(value).startswith('pbkdf2_sha256$')


def verify_password(password, stored_value):
    password = _ensure_string(password)
    stored_value = _ensure_string(stored_value)
    if not password or not stored_value:
        return False
    if not looks_like_password_hash(stored_value):
        return hmac.compare_digest(password, stored_value)
    try:
        _, iterations, salt_hex, digest = stored_value.split('$', 3)
        candidate = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), bytes.fromhex(salt_hex), int(iterations)).hex()
    except Exception:
        return False
    return hmac.compare_digest(candidate, digest)


class Database:
    def __init__(self, db_path=None):
        ensure_data_dir()
        ensure_auth_config_file()
        self.db_path = str(db_path or DB_PATH)
        self._create_schema()
        self._ensure_schema_migrations()
        self._seed_users_from_auth_config()
        self._seed_settings()

    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        conn.execute('PRAGMA journal_mode = WAL')
        conn.execute('PRAGMA synchronous = NORMAL')
        conn.execute('PRAGMA busy_timeout = 5000')
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def now_iso(self):
        return datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    def today_iso(self):
        return date.today().isoformat()

    def day_bounds(self, day_value=None):
        day_value = str(day_value or self.today_iso()).strip()
        start = f'{day_value} 00:00:00'
        end = f'{day_value} 23:59:59'
        return start, end

    def date_bounds(self, start_date=None, end_date=None):
        start_date = str(start_date or self.today_iso()).strip()
        end_date = str(end_date or start_date).strip()
        return f'{start_date} 00:00:00', f'{end_date} 23:59:59'

    def _generate_batch_uid(self, prefix='batch'):
        return f"{prefix}_{datetime.now().strftime('%Y%m%d%H%M%S%f')}_{os.urandom(4).hex()}"

    def _ensure_schema_migrations(self):
        required_columns = {
            'movements': {
                'batch_uid': "TEXT NOT NULL DEFAULT ''",
                'display_quantity_label': "TEXT NOT NULL DEFAULT ''",
                'hidden_from_reports': 'INTEGER NOT NULL DEFAULT 0',
                'deleted_at': "TEXT NOT NULL DEFAULT ''",
                'deleted_by': "TEXT NOT NULL DEFAULT ''",
                'deleted_reason': "TEXT NOT NULL DEFAULT ''",
                'entry_kind': "TEXT NOT NULL DEFAULT ''",
            },
        }
        with self.connection() as conn:
            for table_name, columns in required_columns.items():
                existing = {row['name'] for row in conn.execute(f"PRAGMA table_info({table_name})").fetchall()}
                for column_name, ddl in columns.items():
                    if column_name in existing:
                        continue
                    conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {ddl}")

    def _create_schema(self):
        with self.connection() as conn:
            conn.executescript(
                '''
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    password TEXT NOT NULL DEFAULT '',
                    password_hash TEXT NOT NULL DEFAULT '',
                    role TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS product_variants (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    reference TEXT NOT NULL,
                    base_color TEXT NOT NULL,
                    finish TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(reference, base_color, finish)
                );
                CREATE INDEX IF NOT EXISTS idx_variants_reference ON product_variants(reference, base_color, finish);

                CREATE TABLE IF NOT EXISTS stock_levels (
                    variant_id INTEGER NOT NULL,
                    size TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (variant_id, size),
                    FOREIGN KEY (variant_id) REFERENCES product_variants(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS movements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    variant_id INTEGER NOT NULL,
                    size TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    movement_type TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    created_by TEXT NOT NULL DEFAULT '',
                    external_sale_uid TEXT NOT NULL DEFAULT '',
                    external_sale_number TEXT NOT NULL DEFAULT '',
                    batch_uid TEXT NOT NULL DEFAULT '',
                    display_quantity_label TEXT NOT NULL DEFAULT '',
                    hidden_from_reports INTEGER NOT NULL DEFAULT 0,
                    deleted_at TEXT NOT NULL DEFAULT '',
                    deleted_by TEXT NOT NULL DEFAULT '',
                    deleted_reason TEXT NOT NULL DEFAULT '',
                    entry_kind TEXT NOT NULL DEFAULT '',
                    happened_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (variant_id) REFERENCES product_variants(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_movements_created_at ON movements(created_at);
                CREATE INDEX IF NOT EXISTS idx_movements_type_created_at ON movements(movement_type, created_at);
                CREATE INDEX IF NOT EXISTS idx_movements_variant_size ON movements(variant_id, size);
                CREATE INDEX IF NOT EXISTS idx_movements_external_uid ON movements(external_sale_uid);

                CREATE TABLE IF NOT EXISTS external_sales (
                    sale_uid TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    sale_number TEXT NOT NULL DEFAULT '',
                    sale_status TEXT NOT NULL,
                    variant_id INTEGER,
                    size TEXT NOT NULL DEFAULT '',
                    quantity INTEGER NOT NULL DEFAULT 0,
                    sold_at TEXT NOT NULL DEFAULT '',
                    cancelled_at TEXT NOT NULL DEFAULT '',
                    raw_payload_json TEXT NOT NULL DEFAULT '{}',
                    applied_movement_id INTEGER,
                    reversed_movement_id INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (variant_id) REFERENCES product_variants(id) ON DELETE SET NULL,
                    FOREIGN KEY (applied_movement_id) REFERENCES movements(id) ON DELETE SET NULL,
                    FOREIGN KEY (reversed_movement_id) REFERENCES movements(id) ON DELETE SET NULL
                );
                CREATE INDEX IF NOT EXISTS idx_external_sales_status ON external_sales(sale_status, updated_at);

                CREATE TABLE IF NOT EXISTS processed_files (
                    fingerprint TEXT PRIMARY KEY,
                    source_name TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL DEFAULT '',
                    processed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sync_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_name TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    fingerprint TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    imported_lines INTEGER NOT NULL DEFAULT 0,
                    duplicated_lines INTEGER NOT NULL DEFAULT 0,
                    reversed_lines INTEGER NOT NULL DEFAULT 0,
                    skipped_lines INTEGER NOT NULL DEFAULT 0,
                    error_count INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sync_jobs_created_at ON sync_jobs(created_at DESC);

                CREATE TABLE IF NOT EXISTS integration_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_name TEXT NOT NULL,
                    level TEXT NOT NULL,
                    event_code TEXT NOT NULL,
                    message TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_integration_logs_created_at ON integration_logs(created_at DESC);

                CREATE TABLE IF NOT EXISTS production_recommendations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    reference TEXT NOT NULL,
                    base_color TEXT NOT NULL,
                    finish TEXT NOT NULL DEFAULT '',
                    size TEXT NOT NULL,
                    suggested_quantity INTEGER NOT NULL DEFAULT 0,
                    score REAL NOT NULL DEFAULT 0,
                    confidence INTEGER NOT NULL DEFAULT 0,
                    explanation TEXT NOT NULL DEFAULT '',
                    urgency TEXT NOT NULL DEFAULT 'medium',
                    status TEXT NOT NULL DEFAULT 'active',
                    model_version TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_recommendations_created_at ON production_recommendations(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_recommendations_status ON production_recommendations(status, created_at DESC);

                CREATE TABLE IF NOT EXISTS forecast_accuracy (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recommendation_id INTEGER NOT NULL,
                    evaluated_at TEXT NOT NULL,
                    predicted_quantity INTEGER NOT NULL DEFAULT 0,
                    actual_quantity INTEGER NOT NULL DEFAULT 0,
                    absolute_error INTEGER NOT NULL DEFAULT 0,
                    adherence_percent REAL NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY (recommendation_id) REFERENCES production_recommendations(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_forecast_accuracy_recommendation ON forecast_accuracy(recommendation_id);

                CREATE TABLE IF NOT EXISTS operational_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    reference TEXT NOT NULL DEFAULT '',
                    base_color TEXT NOT NULL DEFAULT '',
                    finish TEXT NOT NULL DEFAULT '',
                    size TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL,
                    resolved INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_operational_alerts_open ON operational_alerts(resolved, created_at DESC);

                CREATE TABLE IF NOT EXISTS notification_dispatches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    channel TEXT NOT NULL,
                    recipient TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '',
                    payload_summary TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_notification_dispatches_created_at ON notification_dispatches(created_at DESC);

                CREATE TABLE IF NOT EXISTS ai_chat_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE INDEX IF NOT EXISTS idx_ai_chat_messages_created_at ON ai_chat_messages(created_at DESC);
                '''
            )
            user_columns = {row['name'] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
            if 'password_hash' not in user_columns:
                conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''")

    def _seed_users_from_auth_config(self):
        payload = _read_json_file(ensure_auth_config_file(), DEFAULT_AUTH_PAYLOAD)
        users = payload.get('users', []) if isinstance(payload, dict) else []
        now = self.now_iso()
        with self.connection() as conn:
            for user in users:
                username = _ensure_string(user.get('username'))
                password_plain = _ensure_string(user.get('password'))
                password_hash = _ensure_string(user.get('password_hash'))
                role = _ensure_string(user.get('role') or 'viewer') or 'viewer'
                display_name = _ensure_string(user.get('display_name') or username) or username
                if not username or not (password_plain or password_hash):
                    continue
                if not password_hash and password_plain:
                    password_hash = hash_password(password_plain)
                conn.execute(
                    '''
                    INSERT INTO users (username, password, password_hash, role, display_name, active, updated_at)
                    VALUES (?, '', ?, ?, ?, 1, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        password = excluded.password,
                        password_hash = excluded.password_hash,
                        role = excluded.role,
                        display_name = excluded.display_name,
                        active = 1,
                        updated_at = excluded.updated_at
                    ''',
                    (username, password_hash, role, display_name, now),
                )

    def _seed_settings(self):
        payload = _read_json_file(ensure_auth_config_file(), DEFAULT_AUTH_PAYLOAD)
        defaults = {
            'reference_suggestions': DEFAULT_REFERENCES,
            'integration_status': STATUS_DEFAULT,
            'intelligence_status': {
                'last_run_at': '',
                'last_daily_report_date': '',
                'last_priority_hash': '',
                'last_priority_sent_at': '',
                'last_message': 'IA aguardando primeira execução.',
                'last_error': '',
                'last_summary': {},
                'last_startup_notification_at': '',
            },
            'intelligence_config': {
                'enabled': True,
                'analysis_interval_seconds': 900,
                'daily_report_hour': 20,
                'daily_report_minute': 0,
                'target_coverage_days': 7,
                'recent_window_days': 7,
                'medium_window_days': 15,
                'long_window_days': 30,
                'priority_threshold': 68,
                'max_priority_notifications_per_run': 3,
                'notification_cooldown_minutes': 180,
            },
            'intelligence_weights': {
                'recent_sales': 1.35,
                'medium_sales': 0.9,
                'long_sales': 0.55,
                'trend': 1.1,
                'negative_stock': 22.0,
                'zero_stock': 14.0,
                'coverage_risk': 16.0,
                'oversupply_penalty': 10.0,
                'reversal_penalty': 0.7,
                'production_penalty': 0.18,
            },
            'llm_config': {
                'enabled': True,
                'provider': 'auto',
                'model': 'gpt-5.4',
                'max_history_messages': 14,
                'max_context_rows': 6,
                'timeout_seconds': 45,
                'fallback_to_local': True,
            },
        }
        for key, value in defaults.items():
            if self.get_setting(key, None) is None:
                self.set_setting(key, value)

        admin_mode = payload.get('admin_mode', {}) if isinstance(payload, dict) else {}
        admin_password_hash = _ensure_string(admin_mode.get('password_hash'))
        admin_password_plain = _ensure_string(admin_mode.get('password')) or 'V220602c'
        if not admin_password_hash:
            admin_password_hash = hash_password(admin_password_plain)
        self.set_setting('carvalho_password_hash', admin_password_hash)

    def set_setting(self, key, value):
        with self.connection() as conn:
            conn.execute(
                '''
                INSERT INTO settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                ''',
                (key, json.dumps(value, ensure_ascii=False), self.now_iso()),
            )

    def get_setting(self, key, default=None):
        with self.connection() as conn:
            row = conn.execute('SELECT value_json FROM settings WHERE key = ?', (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row['value_json'])
        except json.JSONDecodeError:
            return default

    def set_integration_status(self, payload):
        merged = dict(STATUS_DEFAULT)
        merged.update(payload or {})
        self.set_setting('integration_status', merged)
        return merged

    def get_integration_status(self):
        payload = self.get_setting('integration_status', STATUS_DEFAULT) or {}
        merged = dict(STATUS_DEFAULT)
        merged.update(payload)
        return merged

    def authenticate_user(self, username, password):
        username = _ensure_string(username)
        password = _ensure_string(password)
        if not username or not password:
            return None
        with self.connection() as conn:
            row = conn.execute(
                '''
                SELECT username, role, display_name, password, password_hash
                FROM users
                WHERE username = ? AND active = 1
                ''',
                (username,),
            ).fetchone()
            if not row:
                return None
            password_hash = _ensure_string(row['password_hash'])
            password_plain = _ensure_string(row['password'])
            is_valid = False
            if password_hash:
                is_valid = verify_password(password, password_hash)
            elif password_plain:
                is_valid = verify_password(password, password_plain)
                if is_valid:
                    conn.execute(
                        'UPDATE users SET password = ?, password_hash = ?, updated_at = ? WHERE username = ?',
                        ('', hash_password(password_plain), self.now_iso(), username),
                    )
        if not row or not is_valid:
            return None
        role = row['role']
        return {
            'username': row['username'],
            'role': role,
            'display_name': row['display_name'],
            'module': ROLE_TO_MODULE.get(role, 'stock'),
        }

    def verify_admin_password(self, password):
        password = _ensure_string(password)
        stored = self.get_setting('carvalho_password_hash', '')
        if verify_password(password, stored):
            return True
        payload = _read_json_file(ensure_auth_config_file(), DEFAULT_AUTH_PAYLOAD)
        admin_mode = payload.get('admin_mode', {}) if isinstance(payload, dict) else {}
        raw_password = _ensure_string(admin_mode.get('password'))
        if raw_password and password.casefold() == raw_password.casefold():
            return True
        legacy_aliases = ['carvalho', 'administradorcarvalho']
        return password.casefold() in {alias.casefold() for alias in legacy_aliases if alias}

    def list_references(self):
        with self.connection() as conn:
            rows = conn.execute('SELECT DISTINCT reference FROM product_variants ORDER BY reference').fetchall()
        dynamic = [row['reference'] for row in rows]
        suggestions = self.get_setting('reference_suggestions', DEFAULT_REFERENCES) or []
        merged = []
        for value in list(suggestions) + dynamic:
            cleaned = str(value).strip().upper()
            if cleaned and cleaned not in merged:
                merged.append(cleaned)
        return merged

    def register_reference_suggestion(self, reference):
        cleaned = str(reference).strip().upper()
        if not cleaned:
            return
        current = self.get_setting('reference_suggestions', DEFAULT_REFERENCES) or []
        merged = []
        for value in [cleaned] + list(current):
            item = str(value).strip().upper()
            if item and item not in merged:
                merged.append(item)
        self.set_setting('reference_suggestions', merged[:300])

    def list_base_colors(self):
        return list(COLOR_FINISH_MAP.keys())

    def list_finish_options(self, base_color):
        return list(COLOR_FINISH_MAP.get(str(base_color).strip(), []))

    def list_finish_values(self, base_color):
        return [item['value'] for item in self.list_finish_options(base_color)]

    def get_finish_display(self, base_color, finish):
        base_color = str(base_color).strip()
        finish = str(finish or '').strip()
        if not base_color:
            return ''
        options = self.list_finish_options(base_color)
        if not options:
            return ''
        for item in options:
            if item['value'] == finish:
                return item['label']
        return finish

    def normalize_finish(self, base_color, finish):
        base_color = str(base_color).strip()
        finish = str(finish or '').strip()
        if base_color not in COLOR_FINISH_MAP:
            raise ValueError('Selecione uma cor base válida.')
        values = self.list_finish_values(base_color)
        if not values:
            return ''
        if finish not in values:
            raise ValueError(f'Acabamento inválido para a cor {base_color}.')
        return finish

    def compose_material_label(self, base_color, finish=''):
        base_color = str(base_color).strip()
        finish = str(finish or '').strip()
        if not base_color:
            return ''
        finish_display = self.get_finish_display(base_color, finish)
        return finish_display or base_color

    def compose_variant_label(self, reference, base_color, finish=''):
        reference = str(reference).strip().upper()
        material_label = self.compose_material_label(base_color, finish)
        if not reference and not material_label:
            return ''
        if reference and material_label:
            return f'{reference} • {material_label}'
        return reference or material_label

    def _ensure_variant_tx(self, conn, reference, base_color, finish=''):
        reference = str(reference).strip().upper()
        base_color = str(base_color).strip()
        finish = self.normalize_finish(base_color, finish)
        if not reference:
            raise ValueError('Informe a referência.')
        now = self.now_iso()
        conn.execute(
            '''
            INSERT INTO product_variants (reference, base_color, finish, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(reference, base_color, finish) DO UPDATE SET updated_at = excluded.updated_at
            ''',
            (reference, base_color, finish, now, now),
        )
        row = conn.execute(
            'SELECT id, reference, base_color, finish FROM product_variants WHERE reference = ? AND base_color = ? AND finish = ?',
            (reference, base_color, finish),
        ).fetchone()
        variant_id = row['id']
        for size in ALLOWED_SIZES:
            conn.execute(
                '''
                INSERT INTO stock_levels (variant_id, size, quantity, updated_at)
                VALUES (?, ?, 0, ?)
                ON CONFLICT(variant_id, size) DO NOTHING
                ''',
                (variant_id, size, now),
            )
        return {'id': variant_id, 'reference': reference, 'base_color': base_color, 'finish': finish}

    def ensure_variant(self, reference, base_color, finish=''):
        with self.connection() as conn:
            variant = self._ensure_variant_tx(conn, reference, base_color, finish)
        self.register_reference_suggestion(variant['reference'])
        return variant

    def _normalize_size_quantities(self, size_quantities):
        normalized = {}
        for size, quantity in (size_quantities or {}).items():
            key = str(size).strip()
            if key not in ALLOWED_SIZES:
                continue
            raw = str(quantity).strip()
            if raw == '':
                continue
            try:
                value = int(raw)
            except (TypeError, ValueError):
                raise ValueError(f'Quantidade inválida na numeração {key}.')
            if value > 0:
                normalized[key] = value
        if not normalized:
            raise ValueError('Informe ao menos uma quantidade maior que zero.')
        return normalized

    def get_stock_matrix(self, reference, base_color, finish=''):
        reference = str(reference).strip().upper()
        base_color = str(base_color).strip()
        finish = str(finish or '').strip()
        matrix = {size: 0 for size in ALLOWED_SIZES}
        if not reference or not base_color:
            return matrix
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT s.size, s.quantity
                FROM stock_levels s
                JOIN product_variants v ON v.id = s.variant_id
                WHERE v.reference = ? AND v.base_color = ? AND v.finish = ?
                ''',
                (reference, base_color, finish),
            ).fetchall()
        for row in rows:
            matrix[row['size']] = int(row['quantity'])
        return matrix

    def get_variant_snapshot(self, reference, base_color, finish=''):
        matrix = self.get_stock_matrix(reference, base_color, finish)
        total_pairs = sum(matrix.values())
        range_start, range_end = self.day_bounds()
        produced_today = 0
        sold_today = 0
        reversed_today = 0
        if reference and base_color:
            with self.connection() as conn:
                rows = conn.execute(
                    '''
                    SELECT m.movement_type, COALESCE(SUM(m.quantity), 0) AS total
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE v.reference = ? AND v.base_color = ? AND v.finish = ?
                      AND COALESCE(m.hidden_from_reports, 0) = 0
                      AND m.created_at BETWEEN ? AND ?
                    GROUP BY m.movement_type
                    ''',
                    (str(reference).strip().upper(), str(base_color).strip(), str(finish or '').strip(), range_start, range_end),
                ).fetchall()
            for row in rows:
                kind = row['movement_type']
                amount = int(row['total'] or 0)
                if kind == 'production':
                    produced_today += amount
                elif kind == 'sale':
                    sold_today += amount
                elif kind == 'reversal':
                    reversed_today += amount
        return {
            'reference': str(reference).strip().upper(),
            'base_color': str(base_color).strip(),
            'finish': str(finish or '').strip(),
            'matrix': matrix,
            'total_pairs': total_pairs,
            'produced_today': produced_today,
            'sold_today': sold_today,
            'reversed_today': reversed_today,
            'negative_sizes': [size for size, value in matrix.items() if value < 0],
            'variant_label': self.compose_variant_label(reference, base_color, finish),
        }

    def list_stock_overview(self, reference='', base_color='', finish=''):
        clauses = []
        params = []
        reference = str(reference).strip().upper()
        base_color = str(base_color).strip()
        finish = str(finish or '').strip()
        if reference:
            clauses.append('v.reference = ?')
            params.append(reference)
        if base_color:
            clauses.append('v.base_color = ?')
            params.append(base_color)
        if base_color:
            if finish or '' in self.list_finish_values(base_color) or not self.list_finish_options(base_color):
                clauses.append('v.finish = ?')
                params.append(finish)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        with self.connection() as conn:
            rows = conn.execute(
                f'''
                SELECT
                    v.id,
                    v.reference,
                    v.base_color,
                    v.finish,
                    SUM(s.quantity) AS total_pairs,
                    MAX(s.updated_at) AS updated_at,
                    SUM(CASE WHEN s.quantity < 0 THEN 1 ELSE 0 END) AS negative_slots
                FROM product_variants v
                JOIN stock_levels s ON s.variant_id = v.id
                {where_sql}
                GROUP BY v.id
                ORDER BY v.reference, v.base_color, v.finish
                ''',
                params,
            ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    'variant_id': row['id'],
                    'reference': row['reference'],
                    'base_color': row['base_color'],
                    'finish': row['finish'],
                    'variant_label': self.compose_variant_label(row['reference'], row['base_color'], row['finish']),
                    'total_pairs': int(row['total_pairs'] or 0),
                    'updated_at': row['updated_at'] or '',
                    'has_negative': int(row['negative_slots'] or 0) > 0,
                }
            )
        return result


    def _insert_movement_tx(
        self,
        conn,
        variant_id,
        size,
        quantity,
        movement_type,
        origin,
        note='',
        created_by='',
        external_sale_uid='',
        external_sale_number='',
        happened_at='',
        batch_uid='',
        display_quantity_label='',
        hidden_from_reports=0,
        deleted_at='',
        deleted_by='',
        deleted_reason='',
        entry_kind='',
    ):
        now = self.now_iso()
        cursor = conn.execute(
            """
            INSERT INTO movements (
                variant_id, size, quantity, movement_type, origin, note,
                created_by, external_sale_uid, external_sale_number,
                batch_uid, display_quantity_label, hidden_from_reports,
                deleted_at, deleted_by, deleted_reason, entry_kind,
                happened_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                variant_id,
                size,
                int(quantity),
                movement_type,
                origin,
                note,
                created_by or '',
                external_sale_uid or '',
                external_sale_number or '',
                batch_uid or '',
                display_quantity_label or '',
                int(hidden_from_reports or 0),
                deleted_at or '',
                deleted_by or '',
                deleted_reason or '',
                entry_kind or '',
                happened_at or now,
                now,
            ),
        )
        return cursor.lastrowid

    def apply_production(self, reference, base_color, finish, size_quantities, created_by='', entry_kind='manual', note=''):
        payload = self._normalize_size_quantities(size_quantities)
        with self.connection() as conn:
            variant = self._ensure_variant_tx(conn, reference, base_color, finish)
            now = self.now_iso()
            total = 0
            batch_uid = self._generate_batch_uid('production')
            is_full_sheet = dict(payload) == dict(FULL_SHEET_DEFAULT) or str(entry_kind or '').strip().lower() == 'sheet'
            display_quantity_label = 'FICHA' if is_full_sheet else str(sum(int(qty) for qty in payload.values()))
            movement_note = note or ('Ficha Completa' if is_full_sheet else '')
            for size, quantity in payload.items():
                total += quantity
                conn.execute(
                    """
                    UPDATE stock_levels
                    SET quantity = quantity + ?, updated_at = ?
                    WHERE variant_id = ? AND size = ?
                    """,
                    (quantity, now, variant['id'], size),
                )
                self._insert_movement_tx(
                    conn,
                    variant['id'],
                    size,
                    quantity,
                    'production',
                    'production',
                    note=movement_note,
                    created_by=created_by,
                    happened_at=now,
                    batch_uid=batch_uid,
                    display_quantity_label=display_quantity_label,
                    entry_kind='sheet' if is_full_sheet else 'manual',
                )
        self.register_reference_suggestion(variant['reference'])
        return {
            'total_pairs': total,
            'variant': variant,
            'snapshot': self.get_variant_snapshot(reference, base_color, finish),
            'batch_uid': batch_uid,
            'display_quantity_label': display_quantity_label,
            'entry_kind': 'sheet' if is_full_sheet else 'manual',
        }

    def apply_production_entry(self, reference, base_color, finish, size_quantities, created_by='', is_full_sheet=False):
        return self.apply_production(
            reference,
            base_color,
            finish,
            size_quantities,
            created_by=created_by,
            entry_kind='sheet' if is_full_sheet else 'manual',
        )
    def register_sale(
        self,
        reference,
        base_color,
        finish,
        size_quantities,
        created_by='',
        origin='manual_sale',
        note='',
        external_sale_uid='',
        external_sale_number='',
        happened_at='',
    ):
        payload = self._normalize_size_quantities(size_quantities)
        with self.connection() as conn:
            variant = self._ensure_variant_tx(conn, reference, base_color, finish)
            now = self.now_iso()
            total = 0
            for size, quantity in payload.items():
                total += quantity
                conn.execute(
                    '''
                    UPDATE stock_levels
                    SET quantity = quantity - ?, updated_at = ?
                    WHERE variant_id = ? AND size = ?
                    ''',
                    (quantity, now, variant['id'], size),
                )
                self._insert_movement_tx(
                    conn,
                    variant['id'],
                    size,
                    quantity,
                    'sale',
                    origin,
                    note=note,
                    created_by=created_by,
                    external_sale_uid=external_sale_uid,
                    external_sale_number=external_sale_number,
                    happened_at=happened_at or now,
                )
        self.register_reference_suggestion(variant['reference'])
        return {
            'total_pairs': total,
            'variant': variant,
            'snapshot': self.get_variant_snapshot(reference, base_color, finish),
        }

    def _process_external_sale_tx(
        self,
        conn,
        sale_uid,
        source_name,
        sale_number,
        reference,
        base_color,
        finish,
        size,
        quantity,
        sold_at,
        status,
        raw_payload,
        cancelled_at='',
        created_by='upseller',
    ):
        sale_uid = str(sale_uid).strip()
        if not sale_uid:
            raise ValueError('sale_uid é obrigatório para sincronização externa.')
        size = str(size).strip()
        if size not in ALLOWED_SIZES:
            raise ValueError('Numeração inválida recebida da integração.')
        try:
            quantity = int(quantity)
        except (TypeError, ValueError):
            raise ValueError('Quantidade inválida recebida da integração.')
        if quantity <= 0:
            raise ValueError('Quantidade inválida recebida da integração.')
        status = str(status).strip().lower()
        reference = str(reference).strip().upper()
        base_color = str(base_color).strip()
        finish = str(finish or '').strip()
        raw_payload_json = json.dumps(raw_payload or {}, ensure_ascii=False)
        result = None
        register_reference = False
        existing = conn.execute('SELECT * FROM external_sales WHERE sale_uid = ?', (sale_uid,)).fetchone()
        if status == 'sale':
            if existing and existing['sale_status'] in {'applied', 'reversed'}:
                result = 'duplicate'
            else:
                variant = self._ensure_variant_tx(conn, reference, base_color, finish)
                now = self.now_iso()
                conn.execute(
                    'UPDATE stock_levels SET quantity = quantity - ?, updated_at = ? WHERE variant_id = ? AND size = ?',
                    (quantity, now, variant['id'], size),
                )
                movement_id = self._insert_movement_tx(
                    conn,
                    variant['id'],
                    size,
                    quantity,
                    'sale',
                    source_name,
                    created_by=created_by,
                    external_sale_uid=sale_uid,
                    external_sale_number=str(sale_number or ''),
                    happened_at=sold_at or now,
                )
                conn.execute(
                    '''
                    INSERT INTO external_sales (
                        sale_uid, source_name, sale_number, sale_status, variant_id, size, quantity,
                        sold_at, cancelled_at, raw_payload_json, applied_movement_id, reversed_movement_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'applied', ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    ON CONFLICT(sale_uid) DO UPDATE SET
                        source_name = excluded.source_name,
                        sale_number = excluded.sale_number,
                        sale_status = excluded.sale_status,
                        variant_id = excluded.variant_id,
                        size = excluded.size,
                        quantity = excluded.quantity,
                        sold_at = excluded.sold_at,
                        cancelled_at = excluded.cancelled_at,
                        raw_payload_json = excluded.raw_payload_json,
                        applied_movement_id = excluded.applied_movement_id,
                        updated_at = excluded.updated_at
                    ''',
                    (
                        sale_uid,
                        source_name,
                        str(sale_number or ''),
                        variant['id'],
                        size,
                        quantity,
                        sold_at or now,
                        str(cancelled_at or ''),
                        raw_payload_json,
                        movement_id,
                        now,
                        now,
                    ),
                )
                register_reference = True
                result = 'applied'
        elif status == 'cancel':
            now = self.now_iso()
            if not existing:
                conn.execute(
                    '''
                    INSERT INTO external_sales (
                        sale_uid, source_name, sale_number, sale_status, variant_id, size, quantity,
                        sold_at, cancelled_at, raw_payload_json, applied_movement_id, reversed_movement_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, 'cancelled_without_sale', NULL, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                    ON CONFLICT(sale_uid) DO UPDATE SET
                        sale_status = excluded.sale_status,
                        cancelled_at = excluded.cancelled_at,
                        raw_payload_json = excluded.raw_payload_json,
                        updated_at = excluded.updated_at
                    ''',
                    (
                        sale_uid,
                        source_name,
                        str(sale_number or ''),
                        size,
                        quantity,
                        sold_at or '',
                        str(cancelled_at or now),
                        raw_payload_json,
                        now,
                        now,
                    ),
                )
                result = 'skipped'
            elif existing['sale_status'] in {'reversed', 'cancelled_without_sale'}:
                result = 'duplicate'
            elif existing['sale_status'] != 'applied':
                result = 'duplicate'
            else:
                conn.execute(
                    'UPDATE stock_levels SET quantity = quantity + ?, updated_at = ? WHERE variant_id = ? AND size = ?',
                    (existing['quantity'], now, existing['variant_id'], existing['size']),
                )
                movement_id = self._insert_movement_tx(
                    conn,
                    existing['variant_id'],
                    existing['size'],
                    existing['quantity'],
                    'reversal',
                    source_name,
                    note='Cancelamento/estorno recebido da UpSeller.',
                    created_by=created_by,
                    external_sale_uid=sale_uid,
                    external_sale_number=existing['sale_number'],
                    happened_at=cancelled_at or now,
                )
                conn.execute(
                    '''
                    UPDATE external_sales
                    SET sale_status = 'reversed',
                        cancelled_at = ?,
                        raw_payload_json = ?,
                        reversed_movement_id = ?,
                        updated_at = ?
                    WHERE sale_uid = ?
                    ''',
                    (cancelled_at or now, raw_payload_json, movement_id, now, sale_uid),
                )
                result = 'reversed'
        else:
            raise ValueError('Status externo não suportado.')

        if register_reference:
            self.register_reference_suggestion(reference)
        return result

    def process_external_sale(
        self,
        sale_uid,
        source_name,
        sale_number,
        reference,
        base_color,
        finish,
        size,
        quantity,
        sold_at,
        status,
        raw_payload,
        cancelled_at='',
        created_by='upseller',
    ):
        with self.connection() as conn:
            return self._process_external_sale_tx(
                conn,
                sale_uid=sale_uid,
                source_name=source_name,
                sale_number=sale_number,
                reference=reference,
                base_color=base_color,
                finish=finish,
                size=size,
                quantity=quantity,
                sold_at=sold_at,
                status=status,
                raw_payload=raw_payload,
                cancelled_at=cancelled_at,
                created_by=created_by,
            )

    def get_dashboard_metrics(self):
        range_start, range_end = self.day_bounds()
        with self.connection() as conn:
            stock_total = conn.execute('SELECT COALESCE(SUM(quantity), 0) AS total FROM stock_levels').fetchone()['total']
            production_today = conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS total FROM movements WHERE movement_type = 'production' AND COALESCE(hidden_from_reports, 0) = 0 AND created_at BETWEEN ? AND ?",
                (range_start, range_end),
            ).fetchone()['total']
            sales_today = conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS total FROM movements WHERE movement_type = 'sale' AND COALESCE(hidden_from_reports, 0) = 0 AND created_at BETWEEN ? AND ?",
                (range_start, range_end),
            ).fetchone()['total']
            variants_count = conn.execute('SELECT COUNT(*) AS total FROM product_variants').fetchone()['total']
            negative_sizes = conn.execute('SELECT COUNT(*) AS total FROM stock_levels WHERE quantity < 0').fetchone()['total']
            zero_sizes = conn.execute('SELECT COUNT(*) AS total FROM stock_levels WHERE quantity = 0').fetchone()['total']
        return {
            'stock_total': int(stock_total or 0),
            'production_today': int(production_today or 0),
            'sales_today': int(sales_today or 0),
            'variants_count': int(variants_count or 0),
            'negative_sizes': int(negative_sizes or 0),
            'zero_sizes': int(zero_sizes or 0),
        }

    def get_movement_timeline(self, days=7):
        days = max(3, min(int(days or 7), 31))
        end_date = date.today()
        start_date = end_date - timedelta(days=days - 1)
        points = []
        cursor = start_date
        while cursor <= end_date:
            points.append(
                {
                    'date': cursor.isoformat(),
                    'label': cursor.strftime('%d/%m'),
                    'production': 0,
                    'sales': 0,
                    'reversal': 0,
                }
            )
            cursor += timedelta(days=1)
        indexed = {item['date']: item for item in points}
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT substr(created_at, 1, 10) AS movement_date, movement_type, COALESCE(SUM(quantity), 0) AS total
                FROM movements
                WHERE COALESCE(hidden_from_reports, 0) = 0
                  AND created_at BETWEEN ? AND ?
                GROUP BY movement_date, movement_type
                ORDER BY movement_date ASC
                ''',
                self.date_bounds(start_date.isoformat(), end_date.isoformat()),
            ).fetchall()
        for row in rows:
            target = indexed.get(row['movement_date'])
            if not target:
                continue
            movement_type = row['movement_type']
            if movement_type == 'sale':
                target['sales'] = int(row['total'] or 0)
            elif movement_type == 'production':
                target['production'] = int(row['total'] or 0)
            elif movement_type == 'reversal':
                target['reversal'] = int(row['total'] or 0)
        return points

    def get_stock_size_distribution(self, reference='', base_color='', finish=''):
        reference = str(reference or '').strip()
        base_color = str(base_color or '').strip()
        finish = str(finish or '').strip()
        if reference and base_color:
            snapshot = self.get_variant_snapshot(reference, base_color, finish)
            points = []
            for size in ALLOWED_SIZES:
                points.append({'size': size, 'quantity': int(snapshot['matrix'].get(size, 0) or 0)})
            return {
                'scope': 'variant',
                'label': snapshot.get('variant_label') or self.compose_variant_label(reference, base_color, finish),
                'points': points,
                'total': sum(item['quantity'] for item in points),
            }
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT size, COALESCE(SUM(quantity), 0) AS total
                FROM stock_levels
                GROUP BY size
                ORDER BY size ASC
                '''
            ).fetchall()
        quantities = {row['size']: int(row['total'] or 0) for row in rows}
        points = [{'size': size, 'quantity': int(quantities.get(size, 0))} for size in ALLOWED_SIZES]
        return {
            'scope': 'global',
            'label': 'Estoque geral por numeração',
            'points': points,
            'total': sum(item['quantity'] for item in points),
        }

    def list_critical_stock_alerts(self, limit=18):
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT
                    v.reference,
                    v.base_color,
                    v.finish,
                    s.size,
                    s.quantity,
                    s.updated_at,
                    CASE WHEN s.quantity < 0 THEN 'negative' ELSE 'zero' END AS severity
                FROM stock_levels s
                JOIN product_variants v ON v.id = s.variant_id
                WHERE s.quantity <= 0
                ORDER BY
                    CASE WHEN s.quantity < 0 THEN 0 ELSE 1 END,
                    s.quantity ASC,
                    v.reference ASC,
                    v.base_color ASC,
                    v.finish ASC,
                    s.size ASC
                LIMIT ?
                ''',
                (int(limit),),
            ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    'reference': row['reference'],
                    'base_color': row['base_color'],
                    'finish': row['finish'],
                    'size': row['size'],
                    'quantity': int(row['quantity'] or 0),
                    'updated_at': row['updated_at'] or '',
                    'severity': row['severity'],
                    'variant_label': self.compose_variant_label(row['reference'], row['base_color'], row['finish']),
                }
            )
        return result


    def list_recent_movements(self, movement_type=None, limit=50, include_hidden=False):
        clauses = []
        params = []
        if movement_type:
            clauses.append('m.movement_type = ?')
            params.append(movement_type)
        if not include_hidden:
            clauses.append('COALESCE(m.hidden_from_reports, 0) = 0')
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        params.append(int(limit))
        with self.connection() as conn:
            rows = conn.execute(
                f'''
                SELECT
                    m.id,
                    m.movement_type,
                    m.origin,
                    m.note,
                    m.size,
                    m.quantity,
                    m.created_by,
                    m.external_sale_number,
                    m.batch_uid,
                    m.display_quantity_label,
                    m.hidden_from_reports,
                    m.deleted_at,
                    m.deleted_by,
                    m.deleted_reason,
                    m.entry_kind,
                    m.happened_at,
                    m.created_at,
                    v.reference,
                    v.base_color,
                    v.finish
                FROM movements m
                JOIN product_variants v ON v.id = m.variant_id
                {where_sql}
                ORDER BY m.id DESC
                LIMIT ?
                ''',
                params,
            ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    'id': row['id'],
                    'movement_type': row['movement_type'],
                    'origin': row['origin'],
                    'note': row['note'],
                    'size': row['size'],
                    'quantity': int(row['quantity']),
                    'created_by': row['created_by'],
                    'external_sale_number': row['external_sale_number'],
                    'batch_uid': row['batch_uid'],
                    'display_quantity_label': row['display_quantity_label'],
                    'hidden_from_reports': bool(row['hidden_from_reports']),
                    'deleted_at': row['deleted_at'],
                    'deleted_by': row['deleted_by'],
                    'deleted_reason': row['deleted_reason'],
                    'entry_kind': row['entry_kind'],
                    'happened_at': row['happened_at'],
                    'created_at': row['created_at'],
                    'reference': row['reference'],
                    'base_color': row['base_color'],
                    'finish': row['finish'],
                    'variant_label': self.compose_variant_label(row['reference'], row['base_color'], row['finish']),
                }
            )
        return result

    def list_recent_movement_batches(self, movement_type=None, limit=50, include_hidden=False):
        rows = self.list_recent_movements(movement_type=movement_type, limit=max(int(limit or 50) * 8, 100), include_hidden=include_hidden)
        grouped = []
        seen = set()
        for row in rows:
            group_key = row.get('batch_uid') or f"movement_{row['id']}"
            if group_key in seen:
                continue
            seen.add(group_key)
            members = [item for item in rows if (item.get('batch_uid') or f"movement_{item['id']}") == group_key]
            if not members:
                continue
            members = sorted(members, key=lambda item: (item.get('size', ''), item['id']))
            first = members[0]
            total_pairs = sum(int(item.get('quantity', 0) or 0) for item in members)
            raw_quantity_label = str(first.get('display_quantity_label') or '').strip()
            is_sheet_entry = str(first.get('entry_kind') or '').strip().lower() == 'sheet' or raw_quantity_label.upper() == 'FICHA'
            display_quantity_label = 'FICHA' if is_sheet_entry else (raw_quantity_label or str(total_pairs))
            grade = ', '.join(f"{item['size']}: {int(item.get('quantity', 0) or 0)}" for item in members)
            grade_table = ' | '.join(f"{item['size']}: {int(item.get('quantity', 0) or 0)}" for item in members)
            finish_display = self.get_finish_display(first['base_color'], first['finish'])
            color_display = self.compose_material_label(first['base_color'], first['finish'])
            date_part = str(first.get('created_at') or '').split(' ')[0]
            time_part = str(first.get('created_at') or '').split(' ')[1][:5] if ' ' in str(first.get('created_at') or '') else ''
            grouped.append(
                {
                    'id': first['id'],
                    'batch_uid': group_key,
                    'movement_ids': [item['id'] for item in members],
                    'movement_type': first['movement_type'],
                    'reference': first['reference'],
                    'base_color': first['base_color'],
                    'finish': first['finish'],
                    'finish_display': finish_display or '-',
                    'color_display': color_display,
                    'variant_label': self.compose_variant_label(first['reference'], first['base_color'], first['finish']),
                    'quantity_label': display_quantity_label,
                    'launch_label': display_quantity_label,
                    'total_pairs': total_pairs,
                    'total_label': f"{total_pairs} {'par' if total_pairs == 1 else 'pares'}",
                    'entry_kind': 'sheet' if is_sheet_entry else 'manual',
                    'grade_summary': grade,
                    'grade_table_text': grade_table,
                    'created_at': first['created_at'],
                    'date_label': date_part,
                    'time_label': time_part,
                    'note': first.get('note', ''),
                    'created_by': first.get('created_by', ''),
                    'hidden_from_reports': bool(first.get('hidden_from_reports')),
                    'deleted_at': first.get('deleted_at', ''),
                    'deleted_by': first.get('deleted_by', ''),
                    'deleted_reason': first.get('deleted_reason', ''),
                    'card_mode': 'production_table' if first['movement_type'] == 'production' else '',
                    'formatted_line': f"Ref: {first['reference']} • Material: {color_display} • Lançamento: {display_quantity_label} • Hora: {time_part}",
                    'details_line': f"Grade: {grade_table}" if grade_table else '',
                }
            )
        grouped.sort(key=lambda item: item['created_at'], reverse=True)
        return grouped[: int(limit or 50)]

    def list_deleted_production_batches(self, limit=100):
        return [item for item in self.list_recent_movement_batches(movement_type='production', limit=limit, include_hidden=True) if item.get('hidden_from_reports')]

    def reverse_production_movement(self, movement_id, reversed_by='', extra_note=''):
        log_payload = {}
        with self.connection() as conn:
            source = conn.execute(
                '''
                SELECT m.*, v.reference, v.base_color, v.finish
                FROM movements m
                JOIN product_variants v ON v.id = m.variant_id
                WHERE m.id = ?
                ''',
                (int(movement_id),),
            ).fetchone()
            if not source:
                raise ValueError('Lançamento de produção não encontrado.')
            if source['movement_type'] != 'production':
                raise ValueError('Apenas lançamentos de produção podem ser removidos nesta ação.')
            if int(source['hidden_from_reports'] or 0) == 1:
                raise ValueError('Esse lançamento já foi removido anteriormente.')
            batch_uid = str(source['batch_uid'] or '').strip()
            if batch_uid:
                rows = conn.execute(
                    'SELECT * FROM movements WHERE movement_type = ? AND batch_uid = ? AND COALESCE(hidden_from_reports, 0) = 0 ORDER BY id ASC',
                    ('production', batch_uid),
                ).fetchall()
            else:
                rows = [source]
            if not rows:
                raise ValueError('Nenhum item elegível foi encontrado para reversão.')
            now = self.now_iso()
            deleted_reason = str(extra_note or 'Removido no modo Carvalho').strip()
            total_pairs = 0
            for row in rows:
                total_pairs += int(row['quantity'] or 0)
                conn.execute(
                    'UPDATE stock_levels SET quantity = quantity - ?, updated_at = ? WHERE variant_id = ? AND size = ?',
                    (int(row['quantity'] or 0), now, row['variant_id'], row['size']),
                )
                conn.execute(
                    '''
                    UPDATE movements
                    SET hidden_from_reports = 1,
                        deleted_at = ?,
                        deleted_by = ?,
                        deleted_reason = ?
                    WHERE id = ?
                    ''',
                    (now, reversed_by or '', deleted_reason, row['id']),
                )
            variant_label = self.compose_variant_label(source['reference'], source['base_color'], source['finish'])
            result = {
                'movement_id': int(movement_id),
                'batch_uid': batch_uid or f"movement_{movement_id}",
                'total_pairs': total_pairs,
                'variant_label': variant_label,
            }
            log_payload = {
                'movement_id': int(movement_id),
                'batch_uid': batch_uid,
                'deleted_by': reversed_by or '',
                'deleted_reason': deleted_reason,
                'total_pairs': total_pairs,
            }
        self.log_integration(
            'Carvalho',
            'INFO',
            'production_deleted',
            'Lançamento de produção removido pelo modo Carvalho.',
            log_payload,
        )
        return result


    def restore_deleted_production_movement(self, movement_id=None, batch_uid='', restored_by=''):
        log_payload = {}
        with self.connection() as conn:
            rows = []
            batch_uid = str(batch_uid or '').strip()
            if batch_uid:
                rows = conn.execute(
                    '''
                    SELECT m.*, v.reference, v.base_color, v.finish
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE m.movement_type = 'production'
                      AND COALESCE(m.hidden_from_reports, 0) = 1
                      AND m.batch_uid = ?
                    ORDER BY m.id ASC
                    ''',
                    (batch_uid,),
                ).fetchall()
            elif movement_id is not None:
                source = conn.execute(
                    '''
                    SELECT m.*, v.reference, v.base_color, v.finish
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE m.id = ?
                    ''',
                    (int(movement_id),),
                ).fetchone()
                if not source:
                    raise ValueError('Lançamento apagado não encontrado.')
                if source['movement_type'] != 'production':
                    raise ValueError('Apenas produções podem ser restauradas nesta ação.')
                if int(source['hidden_from_reports'] or 0) != 1:
                    raise ValueError('Esse lançamento já está ativo e não está na lixeira.')
                batch_uid = str(source['batch_uid'] or '').strip()
                if batch_uid:
                    rows = conn.execute(
                        '''
                        SELECT m.*, v.reference, v.base_color, v.finish
                        FROM movements m
                        JOIN product_variants v ON v.id = m.variant_id
                        WHERE m.movement_type = 'production'
                          AND COALESCE(m.hidden_from_reports, 0) = 1
                          AND m.batch_uid = ?
                        ORDER BY m.id ASC
                        ''',
                        (batch_uid,),
                    ).fetchall()
                else:
                    rows = [source]
            else:
                raise ValueError('Informe o item que deseja restaurar.')
            if not rows:
                raise ValueError('Nenhum lançamento apagado foi encontrado para restauração.')
            now = self.now_iso()
            total_pairs = 0
            first = rows[0]
            for row in rows:
                qty = int(row['quantity'] or 0)
                total_pairs += qty
                conn.execute(
                    '''
                    INSERT INTO stock_levels (variant_id, size, quantity, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(variant_id, size) DO UPDATE SET
                        quantity = stock_levels.quantity + excluded.quantity,
                        updated_at = excluded.updated_at
                    ''',
                    (row['variant_id'], row['size'], qty, now),
                )
                conn.execute(
                    '''
                    UPDATE movements
                    SET hidden_from_reports = 0,
                        deleted_at = '',
                        deleted_by = '',
                        deleted_reason = ''
                    WHERE id = ?
                    ''',
                    (row['id'],),
                )
            variant_label = self.compose_variant_label(first['reference'], first['base_color'], first['finish'])
            batch_key = batch_uid or f"movement_{first['id']}"
            result = {
                'movement_id': int(first['id']),
                'batch_uid': batch_key,
                'total_pairs': total_pairs,
                'variant_label': variant_label,
            }
            log_payload = {
                'movement_id': int(first['id']),
                'batch_uid': batch_key,
                'restored_by': restored_by or '',
                'total_pairs': total_pairs,
            }
        self.log_integration(
            'Carvalho',
            'INFO',
            'production_restored',
            'Lançamento de produção restaurado da lixeira.',
            log_payload,
        )
        return result

    def purge_deleted_production_batches(self, movement_id=None, batch_uid='', purged_by='', purge_all=False):
        log_payload = {}
        with self.connection() as conn:
            rows = []
            batch_uid = str(batch_uid or '').strip()
            if purge_all:
                rows = conn.execute(
                    '''
                    SELECT m.*, v.reference, v.base_color, v.finish
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE m.movement_type = 'production'
                      AND COALESCE(m.hidden_from_reports, 0) = 1
                    ORDER BY m.id ASC
                    '''
                ).fetchall()
            elif batch_uid:
                rows = conn.execute(
                    '''
                    SELECT m.*, v.reference, v.base_color, v.finish
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE m.movement_type = 'production'
                      AND COALESCE(m.hidden_from_reports, 0) = 1
                      AND m.batch_uid = ?
                    ORDER BY m.id ASC
                    ''',
                    (batch_uid,),
                ).fetchall()
            elif movement_id is not None:
                source = conn.execute(
                    '''
                    SELECT m.*, v.reference, v.base_color, v.finish
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE m.id = ?
                    ''',
                    (int(movement_id),),
                ).fetchone()
                if not source:
                    raise ValueError('Lançamento apagado não encontrado.')
                if source['movement_type'] != 'production' or int(source['hidden_from_reports'] or 0) != 1:
                    raise ValueError('O item informado não está elegível para exclusão permanente.')
                batch_uid = str(source['batch_uid'] or '').strip()
                if batch_uid:
                    rows = conn.execute(
                        '''
                        SELECT m.*, v.reference, v.base_color, v.finish
                        FROM movements m
                        JOIN product_variants v ON v.id = m.variant_id
                        WHERE m.movement_type = 'production'
                          AND COALESCE(m.hidden_from_reports, 0) = 1
                          AND m.batch_uid = ?
                        ORDER BY m.id ASC
                        ''',
                        (batch_uid,),
                    ).fetchall()
                else:
                    rows = [source]
            else:
                raise ValueError('Informe o item que deseja apagar permanentemente.')
            if not rows:
                raise ValueError('Nenhum lançamento apagado foi encontrado para exclusão permanente.')
            ids = [int(row['id']) for row in rows]
            total_pairs = sum(int(row['quantity'] or 0) for row in rows)
            batch_keys = {str(row['batch_uid'] or '').strip() or f"movement_{row['id']}" for row in rows}
            conn.executemany('DELETE FROM movements WHERE id = ?', [(row_id,) for row_id in ids])
            result = {
                'deleted_rows': len(ids),
                'deleted_batches': len(batch_keys),
                'total_pairs': total_pairs,
            }
            log_payload = {
                'purged_by': purged_by or '',
                'deleted_rows': len(ids),
                'deleted_batches': len(batch_keys),
                'total_pairs': total_pairs,
                'purge_all': bool(purge_all),
            }
        self.log_integration(
            'Carvalho',
            'WARNING',
            'production_trash_purged',
            'Itens apagados definitivamente da lixeira de produções.',
            log_payload,
        )
        return result
    def get_report_rows(self, report_type='production', start_date=None, end_date=None, include_hidden=False):
        report_type = str(report_type or 'production').strip().lower()
        if report_type == 'production':
            movement_clause = "m.movement_type = 'production'"
        elif report_type == 'sales':
            movement_clause = "m.movement_type = 'sale'"
        elif report_type == 'all':
            movement_clause = "m.movement_type IN ('production', 'sale', 'reversal')"
        else:
            raise ValueError('Tipo de relatório inválido.')
        start_date = start_date or self.today_iso()
        end_date = end_date or start_date
        hidden_clause = '' if include_hidden else 'AND COALESCE(m.hidden_from_reports, 0) = 0'
        with self.connection() as conn:
            rows = conn.execute(
                f'''
                SELECT
                    m.id,
                    m.movement_type,
                    m.origin,
                    m.note,
                    m.size,
                    m.quantity,
                    m.created_by,
                    m.external_sale_number,
                    m.batch_uid,
                    m.display_quantity_label,
                    m.hidden_from_reports,
                    m.deleted_at,
                    m.deleted_by,
                    m.deleted_reason,
                    m.entry_kind,
                    m.happened_at,
                    m.created_at,
                    v.reference,
                    v.base_color,
                    v.finish
                FROM movements m
                JOIN product_variants v ON v.id = m.variant_id
                WHERE {movement_clause}
                  {hidden_clause}
                  AND m.created_at BETWEEN ? AND ?
                ORDER BY m.created_at DESC, m.id DESC
                ''',
                self.date_bounds(start_date, end_date),
            ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    'id': row['id'],
                    'movement_type': row['movement_type'],
                    'origin': row['origin'],
                    'note': row['note'],
                    'size': row['size'],
                    'quantity': int(row['quantity']),
                    'created_by': row['created_by'],
                    'external_sale_number': row['external_sale_number'],
                    'batch_uid': row['batch_uid'],
                    'display_quantity_label': row['display_quantity_label'],
                    'hidden_from_reports': bool(row['hidden_from_reports']),
                    'deleted_at': row['deleted_at'],
                    'deleted_by': row['deleted_by'],
                    'deleted_reason': row['deleted_reason'],
                    'entry_kind': row['entry_kind'],
                    'happened_at': row['happened_at'],
                    'created_at': row['created_at'],
                    'reference': row['reference'],
                    'base_color': row['base_color'],
                    'finish': row['finish'],
                    'variant_label': self.compose_variant_label(row['reference'], row['base_color'], row['finish']),
                }
            )
        return result
    def was_file_processed(self, fingerprint):
        with self.connection() as conn:
            row = conn.execute('SELECT fingerprint FROM processed_files WHERE fingerprint = ?', (fingerprint,)).fetchone()
        return bool(row)

    def mark_file_processed(self, source_name, fingerprint, filename, status, message=''):
        with self.connection() as conn:
            conn.execute(
                '''
                INSERT INTO processed_files (fingerprint, source_name, filename, status, message, processed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET
                    source_name = excluded.source_name,
                    filename = excluded.filename,
                    status = excluded.status,
                    message = excluded.message,
                    processed_at = excluded.processed_at
                ''',
                (fingerprint, source_name, filename, status, message, self.now_iso()),
            )

    def register_sync_job(
        self,
        source_name,
        filename,
        status,
        message,
        fingerprint='',
        imported_lines=0,
        duplicated_lines=0,
        reversed_lines=0,
        skipped_lines=0,
        error_count=0,
        created_by='',
    ):
        with self.connection() as conn:
            conn.execute(
                '''
                INSERT INTO sync_jobs (
                    source_name, filename, fingerprint, status, message,
                    imported_lines, duplicated_lines, reversed_lines,
                    skipped_lines, error_count, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    source_name,
                    filename,
                    fingerprint,
                    status,
                    message,
                    int(imported_lines or 0),
                    int(duplicated_lines or 0),
                    int(reversed_lines or 0),
                    int(skipped_lines or 0),
                    int(error_count or 0),
                    created_by or '',
                    self.now_iso(),
                ),
            )

    def list_sync_jobs(self, limit=50):
        with self.connection() as conn:
            rows = conn.execute('SELECT * FROM sync_jobs ORDER BY id DESC LIMIT ?', (int(limit),)).fetchall()
        return [dict(row) for row in rows]

    def log_integration(self, source_name, level, event_code, message, payload=None):
        with self.connection() as conn:
            conn.execute(
                '''
                INSERT INTO integration_logs (source_name, level, event_code, message, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ''',
                (
                    source_name,
                    str(level).upper(),
                    event_code,
                    message,
                    json.dumps(payload or {}, ensure_ascii=False),
                    self.now_iso(),
                ),
            )

    def list_integration_logs(self, limit=50, source_name=None):
        if source_name:
            sql = 'SELECT * FROM integration_logs WHERE source_name = ? ORDER BY id DESC LIMIT ?'
            params = (source_name, int(limit))
        else:
            sql = 'SELECT * FROM integration_logs ORDER BY id DESC LIMIT ?'
            params = (int(limit),)
        with self.connection() as conn:
            rows = conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            try:
                item['payload'] = json.loads(item.get('payload_json') or '{}')
            except json.JSONDecodeError:
                item['payload'] = {}
            result.append(item)
        return result

    def list_external_sales(self, limit=50):
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT
                    e.sale_uid,
                    e.source_name,
                    e.sale_number,
                    e.sale_status,
                    e.size,
                    e.quantity,
                    e.sold_at,
                    e.cancelled_at,
                    e.updated_at,
                    v.reference,
                    v.base_color,
                    v.finish
                FROM external_sales e
                LEFT JOIN product_variants v ON v.id = e.variant_id
                ORDER BY e.updated_at DESC, e.sale_uid DESC
                LIMIT ?
                ''',
                (int(limit),),
            ).fetchall()
        result = []
        for row in rows:
            reference = row['reference'] or ''
            base_color = row['base_color'] or ''
            finish = row['finish'] or ''
            result.append(
                {
                    'sale_uid': row['sale_uid'],
                    'source_name': row['source_name'],
                    'sale_number': row['sale_number'],
                    'sale_status': row['sale_status'],
                    'size': row['size'],
                    'quantity': int(row['quantity'] or 0),
                    'sold_at': row['sold_at'],
                    'cancelled_at': row['cancelled_at'],
                    'updated_at': row['updated_at'],
                    'reference': reference,
                    'base_color': base_color,
                    'finish': finish,
                    'variant_label': self.compose_variant_label(reference, base_color, finish) if reference and base_color else 'Venda sem variante mapeada',
                }
            )
        return result


    def replace_active_recommendations(self, recommendations, model_version=''):
        now = self.now_iso()
        with self.connection() as conn:
            conn.execute("UPDATE production_recommendations SET status = 'archived' WHERE status = 'active'")
            for item in recommendations or []:
                conn.execute(
                    '''
                    INSERT INTO production_recommendations (
                        created_at, reference, base_color, finish, size, suggested_quantity,
                        score, confidence, explanation, urgency, status, model_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
                    ''',
                    (
                        now,
                        str(item.get('reference', '')).strip().upper(),
                        str(item.get('base_color', '')).strip(),
                        str(item.get('finish', '')).strip(),
                        str(item.get('size', '')).strip(),
                        int(item.get('suggested_quantity', 0) or 0),
                        float(item.get('score', 0) or 0),
                        int(item.get('confidence', 0) or 0),
                        str(item.get('explanation', '') or ''),
                        str(item.get('urgency', 'medium') or 'medium'),
                        str(model_version or ''),
                    ),
                )

    def list_latest_recommendations(self, limit=10):
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT *
                FROM production_recommendations
                WHERE status = 'active'
                ORDER BY score DESC, confidence DESC, suggested_quantity DESC, id DESC
                LIMIT ?
                ''',
                (int(limit),),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['variant_label'] = self.compose_variant_label(item['reference'], item['base_color'], item['finish'])
            item['suggested_quantity'] = int(item.get('suggested_quantity') or 0)
            item['confidence'] = int(item.get('confidence') or 0)
            item['score'] = float(item.get('score') or 0)
            result.append(item)
        return result

    def replace_operational_alerts(self, alerts):
        now = self.now_iso()
        with self.connection() as conn:
            conn.execute('UPDATE operational_alerts SET resolved = 1 WHERE resolved = 0')
            for item in alerts or []:
                conn.execute(
                    '''
                    INSERT INTO operational_alerts (
                        created_at, alert_type, severity, reference, base_color, finish, size, message, resolved
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
                    ''',
                    (
                        now,
                        str(item.get('alert_type', '')).strip(),
                        str(item.get('severity', 'medium')).strip(),
                        str(item.get('reference', '')).strip().upper(),
                        str(item.get('base_color', '')).strip(),
                        str(item.get('finish', '')).strip(),
                        str(item.get('size', '')).strip(),
                        str(item.get('message', '')).strip(),
                    ),
                )

    def list_open_operational_alerts(self, limit=20):
        with self.connection() as conn:
            rows = conn.execute(
                '''
                SELECT *
                FROM operational_alerts
                WHERE resolved = 0
                ORDER BY CASE severity
                    WHEN 'critical' THEN 4
                    WHEN 'high' THEN 3
                    WHEN 'medium' THEN 2
                    ELSE 1 END DESC,
                    id DESC
                LIMIT ?
                ''',
                (int(limit),),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            if item.get('reference') and item.get('base_color'):
                item['variant_label'] = self.compose_variant_label(item['reference'], item['base_color'], item.get('finish', ''))
            else:
                item['variant_label'] = 'Sistema / Integração'
            result.append(item)
        return result

    def log_notification_dispatch(self, channel, recipient, subject, payload_summary, status, error_message=''):
        with self.connection() as conn:
            conn.execute(
                '''
                INSERT INTO notification_dispatches (
                    created_at, channel, recipient, subject, payload_summary, status, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    self.now_iso(),
                    str(channel or ''),
                    str(recipient or ''),
                    str(subject or ''),
                    str(payload_summary or ''),
                    str(status or ''),
                    str(error_message or ''),
                ),
            )

    def list_notification_dispatches(self, limit=50, channel=None):
        with self.connection() as conn:
            if channel:
                rows = conn.execute(
                    'SELECT * FROM notification_dispatches WHERE channel = ? ORDER BY id DESC LIMIT ?',
                    (str(channel), int(limit)),
                ).fetchall()
            else:
                rows = conn.execute('SELECT * FROM notification_dispatches ORDER BY id DESC LIMIT ?', (int(limit),)).fetchall()
        return [dict(row) for row in rows]

    def log_ai_chat_message(self, role, content, metadata=None):
        with self.connection() as conn:
            conn.execute(
                '''
                INSERT INTO ai_chat_messages (created_at, role, content, metadata_json)
                VALUES (?, ?, ?, ?)
                ''',
                (
                    self.now_iso(),
                    str(role or '').strip() or 'assistant',
                    str(content or '').strip(),
                    json.dumps(metadata or {}, ensure_ascii=False),
                ),
            )

    def list_ai_chat_messages(self, limit=50):
        with self.connection() as conn:
            rows = conn.execute(
                'SELECT * FROM ai_chat_messages ORDER BY id DESC LIMIT ?',
                (int(limit),),
            ).fetchall()
        result = []
        for row in reversed(rows):
            item = dict(row)
            try:
                item['metadata'] = json.loads(item.get('metadata_json') or '{}')
            except json.JSONDecodeError:
                item['metadata'] = {}
            result.append(item)
        return result

