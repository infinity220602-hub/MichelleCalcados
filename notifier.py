from __future__ import annotations

import base64
import json
import os
import smtplib
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Dict, List

from database import BASE_DIR, DATA_DIR, Database


NOTIFICATION_EXAMPLE_PATH = BASE_DIR / 'notification_config.example.json'
NOTIFICATION_CONFIG_PATH = DATA_DIR / 'notification_config.json'

DEFAULT_NOTIFICATION_CONFIG = {
    'email': {
        'enabled': False,
        'smtp_host': '',
        'smtp_port': 587,
        'use_tls': True,
        'username': '',
        'password': '',
        'sender_name': 'Vertix Inteligence',
        'sender_email': '',
        'recipients': ['victor.carvalho0403@icloud.com'],
    },
    'whatsapp': {
        'enabled': False,
        'provider': 'callmebot',
        'recipient_phone': '+5511914796163',
        'callmebot_api_key': '',
        'twilio_account_sid': '',
        'twilio_auth_token': '',
        'twilio_from_number': '',
        'twilio_content_sid_default': '',
        'twilio_content_sid_priority': '',
        'twilio_content_sid_daily_report': '',
        'twilio_content_sid_startup_activation': '',
        'custom_webhook_url': '',
    },
}


class NotificationService:
    def __init__(self, db: Database | None = None, config_path: Path | None = None):
        self.db = db or Database()
        self.config_path = Path(config_path or NOTIFICATION_CONFIG_PATH)
        self._ensure_config_file()

    def _ensure_config_file(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if self.config_path.exists():
            return
        example_payload = dict(DEFAULT_NOTIFICATION_CONFIG)
        NOTIFICATION_EXAMPLE_PATH.write_text(json.dumps(example_payload, ensure_ascii=False, indent=2), encoding='utf-8')
        self.config_path.write_text(json.dumps(example_payload, ensure_ascii=False, indent=2), encoding='utf-8')

    def load_config(self) -> Dict[str, Any]:
        self._ensure_config_file()
        payload = dict(DEFAULT_NOTIFICATION_CONFIG)
        try:
            data = json.loads(self.config_path.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                payload.update(data)
        except Exception:
            pass
        payload['email'] = self._merge_env_email(payload.get('email', {}))
        payload['whatsapp'] = self._merge_env_whatsapp(payload.get('whatsapp', {}))
        return payload

    def _merge_env_email(self, email_cfg: Dict[str, Any]) -> Dict[str, Any]:
        merged = dict(DEFAULT_NOTIFICATION_CONFIG['email'])
        merged.update(email_cfg or {})
        env_map = {
            'smtp_host': os.getenv('VERTIX_SMTP_HOST', ''),
            'smtp_port': os.getenv('VERTIX_SMTP_PORT', ''),
            'username': os.getenv('VERTIX_SMTP_USERNAME', ''),
            'password': os.getenv('VERTIX_SMTP_PASSWORD', ''),
            'sender_email': os.getenv('VERTIX_SMTP_SENDER', ''),
            'sender_name': os.getenv('VERTIX_SMTP_SENDER_NAME', ''),
            'recipients': os.getenv('VERTIX_REPORT_RECIPIENTS', ''),
        }
        for key, value in env_map.items():
            if not value:
                continue
            if key == 'smtp_port':
                try:
                    merged[key] = int(value)
                except ValueError:
                    continue
            elif key == 'recipients':
                merged[key] = [item.strip() for item in value.split(',') if item.strip()]
            else:
                merged[key] = value
        return merged

    def _merge_env_whatsapp(self, wa_cfg: Dict[str, Any]) -> Dict[str, Any]:
        merged = dict(DEFAULT_NOTIFICATION_CONFIG['whatsapp'])
        merged.update(wa_cfg or {})
        env_map = {
            'provider': os.getenv('VERTIX_WHATSAPP_PROVIDER', ''),
            'recipient_phone': os.getenv('VERTIX_WHATSAPP_TO', ''),
            'callmebot_api_key': os.getenv('VERTIX_CALLMEBOT_KEY', ''),
            'twilio_account_sid': os.getenv('VERTIX_TWILIO_SID', ''),
            'twilio_auth_token': os.getenv('VERTIX_TWILIO_TOKEN', ''),
            'twilio_from_number': os.getenv('VERTIX_TWILIO_FROM', ''),
            'twilio_content_sid_default': os.getenv('VERTIX_TWILIO_CONTENT_SID', ''),
            'twilio_content_sid_priority': os.getenv('VERTIX_TWILIO_CONTENT_SID_PRIORITY', ''),
            'twilio_content_sid_daily_report': os.getenv('VERTIX_TWILIO_CONTENT_SID_DAILY_REPORT', ''),
            'twilio_content_sid_startup_activation': os.getenv('VERTIX_TWILIO_CONTENT_SID_STARTUP', ''),
            'custom_webhook_url': os.getenv('VERTIX_WHATSAPP_WEBHOOK', ''),
        }
        for key, value in env_map.items():
            if value:
                merged[key] = value
        return merged

    def send_priority_bundle(self, subject: str, body: str) -> bool:
        email_ok = self.send_email(subject, body)
        whatsapp_ok = self.send_whatsapp(body, message_type='priority')
        return bool(email_ok or whatsapp_ok)

    def get_channel_status(self) -> Dict[str, Any]:
        cfg = self.load_config()
        email_cfg = cfg.get('email', {}) or {}
        recipients = [item.strip() for item in email_cfg.get('recipients', []) if str(item).strip()]
        email_ready = bool(email_cfg.get('enabled') and email_cfg.get('smtp_host') and (email_cfg.get('sender_email') or email_cfg.get('username')) and recipients)
        email_hint = 'SMTP pronto para envio.' if email_ready else 'Preencha host, remetente/usuário e destinatários para ativar o e-mail.'

        wa_cfg = cfg.get('whatsapp', {}) or {}
        provider = str(wa_cfg.get('provider', 'callmebot')).strip().lower()
        phone = str(wa_cfg.get('recipient_phone', '')).strip()
        wa_ready = False
        wa_hint = 'Configure o provedor de WhatsApp para ativar o envio.'
        if wa_cfg.get('enabled') and phone:
            if provider == 'callmebot':
                wa_ready = bool(wa_cfg.get('callmebot_api_key'))
                wa_hint = 'CallMeBot pronto.' if wa_ready else 'Falta informar callmebot_api_key.'
            elif provider == 'twilio':
                wa_ready = bool(wa_cfg.get('twilio_account_sid') and wa_cfg.get('twilio_auth_token') and wa_cfg.get('twilio_from_number'))
                wa_hint = 'Twilio pronto. Para mensagens iniciadas pela empresa fora da janela de 24h, configure um Content SID.' if wa_ready else 'Faltam credenciais do Twilio.'
            elif provider == 'webhook':
                wa_ready = bool(wa_cfg.get('custom_webhook_url'))
                wa_hint = 'Webhook pronto.' if wa_ready else 'Falta informar custom_webhook_url.'
        return {
            'email': {
                'ready': email_ready,
                'hint': email_hint,
                'recipients': recipients,
            },
            'whatsapp': {
                'ready': wa_ready,
                'hint': wa_hint,
                'provider': provider,
                'recipient_phone': phone,
            },
        }

    def _twilio_content_sid_for_type(self, cfg: Dict[str, Any], message_type: str) -> str:
        message_type = str(message_type or 'generic').strip().lower()
        specific_key = f'twilio_content_sid_{message_type}'
        return str(cfg.get(specific_key) or cfg.get('twilio_content_sid_default') or '').strip()

    def send_email(self, subject: str, body: str) -> bool:
        cfg = self.load_config().get('email', {})
        recipients = [item.strip() for item in cfg.get('recipients', []) if str(item).strip()]
        if not cfg.get('enabled') or not recipients:
            self.db.log_notification_dispatch('email', ','.join(recipients), subject, self._compact(body), 'skipped', 'E-mail desativado ou sem destinatários.')
            return False
        host = str(cfg.get('smtp_host', '')).strip()
        port = int(cfg.get('smtp_port', 587) or 587)
        username = str(cfg.get('username', '')).strip()
        password = str(cfg.get('password', '')).strip()
        sender_email = str(cfg.get('sender_email', '')).strip() or username
        sender_name = str(cfg.get('sender_name', 'Vertix Inteligence')).strip() or 'Vertix Inteligence'
        if not host or not sender_email:
            self.db.log_notification_dispatch('email', ','.join(recipients), subject, self._compact(body), 'skipped', 'Configuração SMTP incompleta.')
            return False
        message = MIMEText(body, 'plain', 'utf-8')
        message['Subject'] = subject
        message['From'] = f'{sender_name} <{sender_email}>'
        message['To'] = ', '.join(recipients)
        try:
            if cfg.get('use_tls', True):
                server = smtplib.SMTP(host, port, timeout=25)
                server.starttls(context=ssl.create_default_context())
            else:
                server = smtplib.SMTP_SSL(host, port, timeout=25, context=ssl.create_default_context())
            with server:
                if username and password:
                    server.login(username, password)
                server.sendmail(sender_email, recipients, message.as_string())
            self.db.log_notification_dispatch('email', ','.join(recipients), subject, self._compact(body), 'sent', '')
            return True
        except Exception as exc:
            self.db.log_notification_dispatch('email', ','.join(recipients), subject, self._compact(body), 'error', str(exc))
            return False

    def send_whatsapp(self, body: str, message_type: str = 'generic') -> bool:
        cfg = self.load_config().get('whatsapp', {})
        phone = str(cfg.get('recipient_phone', '')).strip()
        if not cfg.get('enabled') or not phone:
            self.db.log_notification_dispatch('whatsapp', phone, message_type, self._compact(body), 'skipped', 'WhatsApp desativado ou sem destinatário.')
            return False
        provider = str(cfg.get('provider', 'callmebot')).strip().lower()
        try:
            if provider == 'callmebot':
                api_key = str(cfg.get('callmebot_api_key', '')).strip()
                if not api_key:
                    raise RuntimeError('CallMeBot API key não configurada.')
                text = urllib.parse.quote(body)
                phone_clean = ''.join(ch for ch in phone if ch.isdigit())
                url = f'https://api.callmebot.com/whatsapp.php?phone={phone_clean}&text={text}&apikey={urllib.parse.quote(api_key)}'
                with urllib.request.urlopen(url, timeout=20) as response:
                    response.read()
            elif provider == 'twilio':
                sid = str(cfg.get('twilio_account_sid', '')).strip()
                token = str(cfg.get('twilio_auth_token', '')).strip()
                from_number = str(cfg.get('twilio_from_number', '')).strip()
                if not sid or not token or not from_number:
                    raise RuntimeError('Credenciais Twilio incompletas.')
                payload = {'From': from_number, 'To': f'whatsapp:{phone}'}
                content_sid = self._twilio_content_sid_for_type(cfg, message_type)
                if content_sid:
                    payload['ContentSid'] = content_sid
                    payload['ContentVariables'] = json.dumps({'1': body}, ensure_ascii=False)
                else:
                    payload['Body'] = body
                data = urllib.parse.urlencode(payload).encode('utf-8')
                request = urllib.request.Request(
                    f'https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json',
                    data=data,
                    method='POST',
                )
                credentials = base64.b64encode(f'{sid}:{token}'.encode('utf-8')).decode('utf-8')
                request.add_header('Authorization', f'Basic {credentials}')
                request.add_header('Content-Type', 'application/x-www-form-urlencoded')
                try:
                    with urllib.request.urlopen(request, timeout=25) as response:
                        response.read()
                except urllib.error.HTTPError as exc:
                    details = exc.read().decode('utf-8', errors='ignore')
                    raise RuntimeError(f'Twilio respondeu com erro HTTP {exc.code}: {details or exc.reason}') from exc
            elif provider == 'webhook':
                webhook_url = str(cfg.get('custom_webhook_url', '')).strip()
                if not webhook_url:
                    raise RuntimeError('Webhook do WhatsApp não configurado.')
                payload = json.dumps({'to': phone, 'body': body, 'sent_at': datetime.now().isoformat(), 'type': message_type}).encode('utf-8')
                request = urllib.request.Request(webhook_url, data=payload, method='POST')
                request.add_header('Content-Type', 'application/json')
                with urllib.request.urlopen(request, timeout=25) as response:
                    response.read()
            else:
                raise RuntimeError(f'Provider de WhatsApp não suportado: {provider}')
            self.db.log_notification_dispatch('whatsapp', phone, message_type, self._compact(body), 'sent', '')
            return True
        except Exception as exc:
            self.db.log_notification_dispatch('whatsapp', phone, message_type, self._compact(body), 'error', str(exc))
            return False

    def _compact(self, text: str, limit: int = 420) -> str:
        value = ' '.join(str(text or '').split())
        return value[:limit]
