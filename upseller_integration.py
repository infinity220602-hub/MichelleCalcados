from __future__ import annotations

import csv
import fnmatch
import hashlib
import json
import os
import urllib.error
import urllib.request
from copy import deepcopy
from io import BytesIO, StringIO
from pathlib import Path

from database import COLOR_FINISH_MAP, Database, STATUS_DEFAULT

try:
    from openpyxl import load_workbook
except ImportError:  # pragma: no cover - dependência opcional documentada ao usuário.
    load_workbook = None


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / 'upseller_config.json'
CONFIG_EXAMPLE_PATH = BASE_DIR / 'upseller_config.example.json'
DEFAULT_CONFIG = {
    'enabled': True,
    'source_name': 'UpSeller',
    'watch_folder': '',
    'file_patterns': ['*.csv', '*.json', '*.xlsx'],
    'scan_interval_seconds': 20,
    'source_url': '',
    'source_url_enabled': False,
    'request_timeout_seconds': 15,
    'request_headers': {},
    'auth_bearer_token': '',
    'auth_cookie': '',
    'xlsx_sheet_name': '',
    'allow_missing_status_as_sale': True,
    'field_mapping': {
        'sale_id': ['sale_id', 'pedido', 'order_id', 'id_pedido', 'id'],
        'line_id': ['line_id', 'item_id', 'id_item'],
        'reference': ['reference', 'referencia', 'sku', 'codigo'],
        'base_color': ['base_color', 'cor_base', 'cor'],
        'finish': ['finish', 'acabamento', 'material'],
        'size': ['size', 'tamanho', 'numeracao', 'numeração'],
        'quantity': ['quantity', 'qtd', 'quantidade'],
        'sold_at': ['sold_at', 'data_venda', 'created_at'],
        'cancelled_at': ['cancelled_at', 'cancelado_em', 'data_cancelamento'],
        'status': ['status', 'situacao', 'status_pedido'],
    },
    'status_map': {
        'paid': 'sale',
        'approved': 'sale',
        'completed': 'sale',
        'concluido': 'sale',
        'concluído': 'sale',
        'pago': 'sale',
        'cancelled': 'cancel',
        'canceled': 'cancel',
        'cancelado': 'cancel',
        'estornado': 'cancel',
        'refunded': 'cancel',
        'devolvido': 'cancel',
    },
}


CONNECTION_TEST_SETTING_KEY = 'integration_connection_test'


class UpSellerIntegrationService:

    def __init__(self, db=None, config_path=None):
        self.db = db or Database()
        self.config_path = Path(config_path or CONFIG_PATH)
        self._ensure_config_file()

    def _ensure_config_file(self):
        if self.config_path.exists():
            return
        if CONFIG_EXAMPLE_PATH.exists():
            try:
                payload = json.loads(CONFIG_EXAMPLE_PATH.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                payload = deepcopy(DEFAULT_CONFIG)
            merged = self._deep_merge(DEFAULT_CONFIG, payload)
            self.config_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding='utf-8')
            return
        self.config_path.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding='utf-8')

    def _deep_merge(self, base, update):
        result = deepcopy(base)
        for key, value in (update or {}).items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = self._deep_merge(result[key], value)
            else:
                result[key] = value
        return result

    def load_config(self):
        self._ensure_config_file()
        try:
            payload = json.loads(self.config_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            payload = deepcopy(DEFAULT_CONFIG)
        return self._deep_merge(DEFAULT_CONFIG, payload)

    def save_config(self, config):
        merged = self._deep_merge(self.load_config(), config)
        self.config_path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding='utf-8')
        self.db.log_integration(merged.get('source_name', 'UpSeller'), 'INFO', 'config_saved', 'Configuração da integração atualizada.', merged)
        return merged

    def get_last_summary(self):
        return self.db.get_integration_status()

    def list_sync_logs(self, limit=50):
        return self.db.list_sync_jobs(limit=limit)

    def list_synced_sales(self, limit=50):
        return self.db.list_external_sales(limit=limit)

    def list_integration_logs(self, limit=50):
        return self.db.list_integration_logs(limit=limit, source_name=self.load_config().get('source_name', 'UpSeller'))

    def _save_connection_snapshot(self, payload):
        merged = {
            'checked_at': self.db.now_iso(),
            'source_name': 'UpSeller',
            'connected': False,
            'folder_ready': False,
            'pending_files': 0,
            'url_ready': False,
            'url_enabled': False,
            'method_label': 'Configuração local',
            'message': 'Defina a fonte que será monitorada para sincronizar as vendas.',
            'url_error': '',
        }
        merged.update(payload or {})
        self.db.set_setting(CONNECTION_TEST_SETTING_KEY, merged)
        return merged

    def _build_passive_connection_snapshot(self, config=None, status=None):
        config = config or self.load_config()
        status = status or self.db.get_integration_status()
        folder_path = str(config.get('watch_folder', '') or '').strip()
        source_url = str(config.get('source_url', '') or '').strip()
        url_enabled = bool(config.get('source_url_enabled'))
        folder_ready = bool(folder_path and os.path.isdir(folder_path))
        pending_files = 0
        if folder_ready:
            patterns = config.get('file_patterns') or ['*.csv', '*.json', '*.xlsx']
            try:
                for entry in os.listdir(folder_path):
                    if any(fnmatch.fnmatch(entry.lower(), pattern.lower()) for pattern in patterns):
                        pending_files += 1
            except OSError:
                pending_files = 0

        if folder_ready and url_enabled and source_url:
            method_label = 'Pasta monitorada + URL segura'
        elif folder_ready:
            method_label = 'Pasta monitorada'
        elif url_enabled and source_url:
            method_label = 'URL segura'
        else:
            method_label = 'Configuração local'

        state = status.get('state', 'idle')
        connected = bool(status.get('connected'))
        if state == 'live':
            message = status.get('message') or 'Integração ativa e sincronizando normalmente.'
        elif state == 'partial':
            message = status.get('message') or 'Integração com falha parcial. Verifique os logs.'
        elif state == 'error':
            message = status.get('message') or 'Falha na integração. Verifique a conexão configurada.'
        elif state == 'syncing':
            message = status.get('message') or 'Sincronização em andamento.'
        elif state == 'disabled':
            message = 'Integração desativada.'
        elif folder_path or source_url:
            message = status.get('message') or 'Fonte configurada aguardando próxima varredura automática.'
        else:
            message = 'Defina uma pasta monitorada e/ou uma URL segura para iniciar a sincronização.'

        return {
            'checked_at': self.db.now_iso(),
            'source_name': config.get('source_name', 'UpSeller'),
            'connected': connected,
            'folder_ready': folder_ready,
            'pending_files': pending_files,
            'url_ready': connected and bool(url_enabled and source_url),
            'url_enabled': url_enabled,
            'method_label': method_label,
            'message': message,
            'url_error': '',
            'state': state,
        }

    def get_cached_connection_test(self):
        config = self.load_config()
        status = self.db.get_integration_status()
        cached = self.db.get_setting(CONNECTION_TEST_SETTING_KEY, None)
        if isinstance(cached, dict) and cached:
            payload = dict(cached)
            payload.setdefault('source_name', config.get('source_name', 'UpSeller'))
            payload.setdefault('url_enabled', bool(config.get('source_url_enabled')))
            return payload
        return self._build_passive_connection_snapshot(config, status)

    def test_connection(self, persist=True, log_event=True):
        config = self.load_config()
        source_name = config.get('source_name', 'UpSeller')
        folder_path = str(config.get('watch_folder', '') or '').strip()
        source_url = str(config.get('source_url', '') or '').strip()
        url_enabled = bool(config.get('source_url_enabled'))
        folder_ready = bool(folder_path and os.path.isdir(folder_path))
        folder_matches = 0
        if folder_ready:
            patterns = config.get('file_patterns') or ['*.csv', '*.json', '*.xlsx']
            try:
                for entry in os.listdir(folder_path):
                    if any(fnmatch.fnmatch(entry.lower(), pattern.lower()) for pattern in patterns):
                        folder_matches += 1
            except OSError:
                folder_matches = 0

        url_ready = False
        url_error = ''
        if url_enabled and source_url:
            try:
                request = urllib.request.Request(source_url, headers=self._build_headers(config))
                timeout = max(5, int(config.get('request_timeout_seconds', 15) or 15))
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    response.read(1)
                    url_ready = True
            except Exception as exc:  # pragma: no cover - depende da fonte externa.
                url_error = str(exc)

        if folder_ready and url_ready:
            method_label = 'Pasta monitorada + URL segura'
        elif folder_ready:
            method_label = 'Pasta monitorada'
        elif url_enabled and source_url:
            method_label = 'URL segura'
        else:
            method_label = 'Configuração local'

        connected = folder_ready or url_ready
        if connected:
            if folder_ready:
                message = f'Conexão operacional validada. Pasta pronta com {folder_matches} arquivo(s) compatível(is).'
            else:
                message = 'Conexão operacional validada pela URL configurada.'
        elif url_error:
            message = f'Falha ao validar a URL configurada: {url_error}'
        elif folder_path:
            message = 'A pasta monitorada informada ainda não está acessível.'
        else:
            message = 'Defina uma pasta monitorada e/ou uma URL segura para iniciar a sincronização.'

        payload = {
            'checked_at': self.db.now_iso(),
            'source_name': source_name,
            'connected': connected,
            'folder_ready': folder_ready,
            'pending_files': folder_matches,
            'url_ready': url_ready,
            'url_enabled': url_enabled,
            'method_label': method_label,
            'message': message,
            'url_error': url_error,
        }
        if persist:
            self._save_connection_snapshot(payload)
        if log_event:
            self.db.log_integration(source_name, 'INFO' if connected else 'WARNING', 'connection_test', message, payload)
        return payload

    def build_connection_summary(self, active_test=False):
        config = self.load_config()
        status = self.db.get_integration_status()
        if active_test:
            test = self.test_connection(persist=True, log_event=False)
        else:
            test = self.get_cached_connection_test()
            if not test:
                test = self._build_passive_connection_snapshot(config, status)
        return {
            'source_name': config.get('source_name', 'UpSeller'),
            'enabled': bool(config.get('enabled', True)),
            'watch_folder': str(config.get('watch_folder', '') or '').strip(),
            'source_url': str(config.get('source_url', '') or '').strip(),
            'source_url_enabled': bool(config.get('source_url_enabled', False)),
            'scan_interval_seconds': int(config.get('scan_interval_seconds', 20) or 20),
            'last_state': status.get('state', 'idle'),
            'last_sync_at': status.get('scanned_at', ''),
            'imported_records': int(status.get('imported_records', 0) or 0),
            'duplicated_records': int(status.get('duplicated_records', 0) or 0),
            'reversed_records': int(status.get('reversed_records', 0) or 0),
            'skipped_records': int(status.get('skipped_records', 0) or 0),
            'message': status.get('message', ''),
            'connection_test': test,
        }

    def scan_all_sources(self, created_by='upseller', force=False):
        config = self.load_config()
        source_name = config.get('source_name', 'UpSeller')
        if not config.get('enabled', True):
            summary = dict(STATUS_DEFAULT)
            summary.update(
                {
                    'state': 'disabled',
                    'message': 'Integração desativada.',
                    'connected': False,
                    'scanned_at': self.db.now_iso(),
                    'source_name': source_name,
                }
            )
            self.db.set_integration_status(summary)
            self._save_connection_snapshot(self._build_passive_connection_snapshot(config, summary))
            return summary

        start_state = dict(STATUS_DEFAULT)
        start_state.update(
            {
                'state': 'syncing',
                'message': 'Sincronizando com a UpSeller...',
                'connected': False,
                'scanned_at': self.db.now_iso(),
                'source_name': source_name,
            }
        )
        self.db.set_integration_status(start_state)

        imported_files = 0
        imported_records = 0
        duplicated_records = 0
        reversed_records = 0
        skipped_records = 0
        error_count = 0
        errors = []
        connected = False
        details = []

        watch_folder = str(config.get('watch_folder', '') or '').strip()
        if watch_folder:
            folder_summary = self._scan_folder(watch_folder, config, created_by=created_by, force=force)
            imported_files += folder_summary['imported_files']
            imported_records += folder_summary['imported_records']
            duplicated_records += folder_summary['duplicated_records']
            reversed_records += folder_summary['reversed_records']
            skipped_records += folder_summary['skipped_records']
            error_count += folder_summary['error_count']
            connected = connected or folder_summary['connected']
            errors.extend(folder_summary['errors'])
            details.extend(folder_summary['details'])

        source_url = str(config.get('source_url', '') or '').strip()
        if config.get('source_url_enabled') and source_url:
            try:
                result = self.import_url_source(source_url, created_by=created_by, force=force)
                details.append(result)
                connected = True
                if result['status'] == 'skipped':
                    imported_files += 0
                else:
                    imported_files += 1
                imported_records += int(result.get('imported_lines', 0))
                duplicated_records += int(result.get('duplicated_lines', 0))
                reversed_records += int(result.get('reversed_lines', 0))
                skipped_records += int(result.get('skipped_lines', 0))
                error_count += len(result.get('errors', []))
                errors.extend(result.get('errors', []))
            except Exception as exc:
                error_count += 1
                errors.append(f'URL: {exc}')
                self.db.log_integration(source_name, 'ERROR', 'url_scan_error', 'Falha ao ler a URL configurada.', {'url': source_url, 'error': str(exc)})

        if errors and connected:
            state = 'partial'
        elif errors:
            state = 'error'
        elif connected:
            state = 'live'
        else:
            state = 'idle'

        if state == 'live':
            message = f'Integração ativa. Arquivos/fontes processados: {imported_files}. Registros aplicados: {imported_records}.'
        elif state == 'partial':
            message = f'Sincronização parcial. Aplicados: {imported_records}. Duplicados: {duplicated_records}. Erros: {error_count}.'
        elif state == 'error':
            message = 'Falha na sincronização. Verifique os logs da integração.'
        else:
            message = 'Nenhuma fonte ativa configurada para sincronização automática.'

        summary = dict(STATUS_DEFAULT)
        summary.update(
            {
                'state': state,
                'message': message,
                'connected': connected,
                'scanned_at': self.db.now_iso(),
                'source_name': source_name,
                'imported_files': imported_files,
                'imported_records': imported_records,
                'duplicated_records': duplicated_records,
                'reversed_records': reversed_records,
                'skipped_records': skipped_records,
                'error_count': error_count,
                'errors': errors[:30],
                'details': details[:20],
            }
        )
        self.db.set_integration_status(summary)
        self._save_connection_snapshot(self._build_passive_connection_snapshot(config, summary))
        self.db.log_integration(source_name, 'INFO', 'sync_finished', message, summary)
        return summary

    def _scan_folder(self, folder_path, config, created_by='upseller', force=False):
        source_name = config.get('source_name', 'UpSeller')
        if not os.path.isdir(folder_path):
            return {
                'connected': False,
                'imported_files': 0,
                'imported_records': 0,
                'duplicated_records': 0,
                'reversed_records': 0,
                'skipped_records': 0,
                'error_count': 1,
                'errors': [f'Pasta não encontrada: {folder_path}'],
                'details': [],
            }
        patterns = config.get('file_patterns') or ['*.csv', '*.json', '*.xlsx']
        imported_files = 0
        imported_records = 0
        duplicated_records = 0
        reversed_records = 0
        skipped_records = 0
        error_count = 0
        errors = []
        details = []
        for filename in sorted(os.listdir(folder_path)):
            full_path = os.path.join(folder_path, filename)
            if not os.path.isfile(full_path):
                continue
            if not self._match_patterns(filename, patterns):
                continue
            try:
                result = self.import_sales_file(full_path, created_by=created_by, force=force)
                details.append(result)
                if result['status'] != 'skipped':
                    imported_files += 1
                imported_records += int(result.get('imported_lines', 0))
                duplicated_records += int(result.get('duplicated_lines', 0))
                reversed_records += int(result.get('reversed_lines', 0))
                skipped_records += int(result.get('skipped_lines', 0))
                error_count += len(result.get('errors', []))
                errors.extend(result.get('errors', []))
            except Exception as exc:
                error_count += 1
                errors.append(f'{filename}: {exc}')
                self.db.log_integration(source_name, 'ERROR', 'folder_import_error', 'Falha ao importar arquivo da pasta monitorada.', {'filename': filename, 'error': str(exc)})
        return {
            'connected': True,
            'imported_files': imported_files,
            'imported_records': imported_records,
            'duplicated_records': duplicated_records,
            'reversed_records': reversed_records,
            'skipped_records': skipped_records,
            'error_count': error_count,
            'errors': errors,
            'details': details,
        }

    def _match_patterns(self, filename, patterns):
        name = str(filename)
        for pattern in patterns:
            if fnmatch.fnmatch(name.lower(), str(pattern).lower()):
                return True
        return False

    def import_sales_file(self, file_path, created_by='upseller', force=False):
        file_path = str(file_path)
        filename = os.path.basename(file_path)
        raw_bytes = Path(file_path).read_bytes()
        extension = Path(filename).suffix.lower()
        fingerprint = hashlib.sha256(raw_bytes).hexdigest()
        source_name = self.load_config().get('source_name', 'UpSeller')
        if not force and self.db.was_file_processed(fingerprint):
            message = 'Arquivo já processado anteriormente com o mesmo conteúdo.'
            self.db.register_sync_job(source_name, filename, 'skipped', message, fingerprint=fingerprint, created_by=created_by)
            return {'status': 'skipped', 'message': message, 'filename': filename, 'fingerprint': fingerprint, 'imported_lines': 0, 'duplicated_lines': 0, 'reversed_lines': 0, 'skipped_lines': 0, 'errors': []}
        records = self._records_from_bytes(raw_bytes, extension)
        result = self._import_records(records, filename, fingerprint, created_by=created_by)
        self.db.mark_file_processed(source_name, fingerprint, filename, result['status'], result['message'])
        return result

    def import_url_source(self, source_url, created_by='upseller', force=False):
        config = self.load_config()
        headers = self._build_headers(config)
        request = urllib.request.Request(source_url, headers=headers)
        with urllib.request.urlopen(request, timeout=int(config.get('request_timeout_seconds', 15) or 15)) as response:
            raw_bytes = response.read()
            content_type = response.headers.get('Content-Type', '').lower()
        if 'json' in content_type:
            extension = '.json'
        elif 'csv' in content_type:
            extension = '.csv'
        elif 'sheet' in content_type or 'excel' in content_type:
            extension = '.xlsx'
        else:
            extension = Path(source_url).suffix.lower() or '.json'
        fingerprint = hashlib.sha256(raw_bytes).hexdigest()
        source_name = config.get('source_name', 'UpSeller')
        filename = f'url::{source_url}'
        if not force and self.db.was_file_processed(fingerprint):
            message = 'Conteúdo remoto já processado anteriormente com o mesmo conteúdo.'
            self.db.register_sync_job(source_name, filename, 'skipped', message, fingerprint=fingerprint, created_by=created_by)
            return {'status': 'skipped', 'message': message, 'filename': filename, 'fingerprint': fingerprint, 'imported_lines': 0, 'duplicated_lines': 0, 'reversed_lines': 0, 'skipped_lines': 0, 'errors': []}
        records = self._records_from_bytes(raw_bytes, extension)
        result = self._import_records(records, filename, fingerprint, created_by=created_by)
        self.db.mark_file_processed(source_name, fingerprint, filename, result['status'], result['message'])
        return result

    def _build_headers(self, config):
        headers = {'User-Agent': 'VertixInteligenceSync/3.0'}
        dynamic = config.get('request_headers') or {}
        for key, value in dynamic.items():
            if str(key).strip() and str(value).strip():
                headers[str(key).strip()] = str(value).strip()
        token = str(config.get('auth_bearer_token', '') or '').strip()
        cookie = str(config.get('auth_cookie', '') or '').strip()
        if token:
            headers['Authorization'] = f'Bearer {token}'
        if cookie:
            headers['Cookie'] = cookie
        return headers

    def _records_from_bytes(self, raw_bytes, extension):
        extension = extension.lower()
        if extension == '.csv':
            text = raw_bytes.decode('utf-8-sig', errors='replace')
            return list(csv.DictReader(StringIO(text)))
        if extension == '.json':
            payload = json.loads(raw_bytes.decode('utf-8-sig', errors='replace'))
            if isinstance(payload, list):
                return payload
            if isinstance(payload, dict):
                for key in ('items', 'records', 'data', 'sales', 'vendas'):
                    if isinstance(payload.get(key), list):
                        return payload[key]
                return [payload]
            return []
        if extension == '.xlsx':
            if load_workbook is None:
                raise RuntimeError('A dependência openpyxl não está instalada para leitura de XLSX.')
            workbook = load_workbook(BytesIO(raw_bytes), data_only=True)
            sheet_name = self.load_config().get('xlsx_sheet_name', '').strip()
            worksheet = workbook[sheet_name] if sheet_name and sheet_name in workbook.sheetnames else workbook[workbook.sheetnames[0]]
            rows = list(worksheet.iter_rows(values_only=True))
            if not rows:
                return []
            headers = [str(cell).strip() if cell is not None else '' for cell in rows[0]]
            records = []
            for row in rows[1:]:
                record = {}
                for idx, header in enumerate(headers):
                    if not header:
                        continue
                    record[header] = row[idx] if idx < len(row) else None
                records.append(record)
            return records
        raise ValueError('Formato de arquivo não suportado pela integração.')

    def _normalize_key(self, value):
        return (
            str(value or '')
            .strip()
            .lower()
            .replace('ç', 'c')
            .replace('ã', 'a')
            .replace('á', 'a')
            .replace('é', 'e')
            .replace('í', 'i')
            .replace('ó', 'o')
            .replace('ú', 'u')
        )

    def _pick_field(self, record, aliases):
        normalized = {self._normalize_key(key): value for key, value in record.items()}
        for alias in aliases:
            key = self._normalize_key(alias)
            if key in normalized and normalized[key] not in (None, ''):
                return normalized[key]
        return ''

    def _normalize_record(self, record):
        config = self.load_config()
        mapping = config.get('field_mapping', {})
        sale_id = str(self._pick_field(record, mapping.get('sale_id', []))).strip()
        line_id = str(self._pick_field(record, mapping.get('line_id', []))).strip()
        reference = str(self._pick_field(record, mapping.get('reference', []))).strip().upper()
        base_color = str(self._pick_field(record, mapping.get('base_color', []))).strip().title()
        finish = str(self._pick_field(record, mapping.get('finish', []))).strip().title()
        size = str(self._pick_field(record, mapping.get('size', []))).strip()
        quantity_raw = self._pick_field(record, mapping.get('quantity', []))
        sold_at = str(self._pick_field(record, mapping.get('sold_at', []))).strip()
        cancelled_at = str(self._pick_field(record, mapping.get('cancelled_at', []))).strip()
        status_raw = str(self._pick_field(record, mapping.get('status', []))).strip().lower()
        if not status_raw and config.get('allow_missing_status_as_sale', True):
            status_raw = 'sale'
        status = config.get('status_map', {}).get(status_raw, status_raw)
        try:
            quantity = int(float(str(quantity_raw).replace(',', '.')))
        except (TypeError, ValueError):
            quantity = 0
        if base_color not in COLOR_FINISH_MAP:
            raise ValueError(f'Cor base inválida ou não mapeada: {base_color or "(vazia)"}.')
        finish_values = [item['value'] for item in COLOR_FINISH_MAP[base_color]]
        if finish_values and finish not in finish_values:
            raise ValueError(f'Acabamento {finish or "(vazio)"} não pertence à cor base {base_color}.')
        if not finish_values:
            finish = ''
        if not sale_id:
            raise ValueError('sale_id ausente no registro importado.')
        if not reference:
            raise ValueError('referência ausente no registro importado.')
        if status not in {'sale', 'cancel'}:
            raise ValueError(f'Status não suportado: {status_raw or status}.')
        sale_uid = '|'.join([sale_id, line_id or '1', reference, base_color, finish or '-', size])
        return {
            'sale_uid': sale_uid,
            'sale_number': sale_id,
            'reference': reference,
            'base_color': base_color,
            'finish': finish,
            'size': size,
            'quantity': quantity,
            'sold_at': sold_at,
            'cancelled_at': cancelled_at,
            'status': status,
            'raw_payload': record,
        }

    def _import_records(self, records, filename, fingerprint, created_by='upseller'):
        source_name = self.load_config().get('source_name', 'UpSeller')
        imported_lines = 0
        duplicated_lines = 0
        reversed_lines = 0
        skipped_lines = 0
        errors = []
        with self.db.connection() as conn:
            for index, record in enumerate(records, start=2):
                try:
                    normalized = self._normalize_record(record)
                    result = self.db._process_external_sale_tx(
                        conn,
                        sale_uid=normalized['sale_uid'],
                        source_name=source_name,
                        sale_number=normalized['sale_number'],
                        reference=normalized['reference'],
                        base_color=normalized['base_color'],
                        finish=normalized['finish'],
                        size=normalized['size'],
                        quantity=normalized['quantity'],
                        sold_at=normalized['sold_at'],
                        status=normalized['status'],
                        raw_payload=normalized['raw_payload'],
                        cancelled_at=normalized['cancelled_at'],
                        created_by=created_by,
                    )
                    if result == 'applied':
                        imported_lines += 1
                    elif result == 'reversed':
                        reversed_lines += 1
                    elif result == 'duplicate':
                        duplicated_lines += 1
                    else:
                        skipped_lines += 1
                except Exception as exc:
                    skipped_lines += 1
                    errors.append(f'Linha {index}: {exc}')
                    self.db.log_integration(source_name, 'ERROR', 'line_import_error', 'Falha ao importar linha externa.', {'line_number': index, 'error': str(exc), 'record': record})
        status = 'success' if not errors else 'partial'
        message = (
            f'Fonte processada. Aplicados: {imported_lines}. '
            f'Duplicados: {duplicated_lines}. Revertidos: {reversed_lines}. Ignorados: {skipped_lines}.'
        )
        self.db.register_sync_job(
            source_name,
            filename,
            status,
            message,
            fingerprint=fingerprint,
            imported_lines=imported_lines,
            duplicated_lines=duplicated_lines,
            reversed_lines=reversed_lines,
            skipped_lines=skipped_lines,
            error_count=len(errors),
            created_by=created_by,
        )
        self.db.log_integration(source_name, 'INFO', 'source_processed', message, {'filename': filename, 'errors': errors[:20]})
        return {
            'status': status,
            'message': message,
            'filename': filename,
            'fingerprint': fingerprint,
            'imported_lines': imported_lines,
            'duplicated_lines': duplicated_lines,
            'reversed_lines': reversed_lines,
            'skipped_lines': skipped_lines,
            'errors': errors,
        }
