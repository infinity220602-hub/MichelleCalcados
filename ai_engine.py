from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List

from database import Database
from notifier import NotificationService

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover - dependência opcional documentada ao usuário.
    OpenAI = None


MODEL_VERSION = 'vertix-ai-2.0'


class InventoryAIEngine:
    def __init__(self, db: Database | None = None, notifier: NotificationService | None = None):
        self.db = db or Database()
        self.notifier = notifier or NotificationService(self.db)

    def get_config(self) -> Dict[str, Any]:
        default = {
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
        }
        payload = self.db.get_setting('intelligence_config', default) or {}
        merged = dict(default)
        merged.update(payload)
        return merged

    def get_status(self) -> Dict[str, Any]:
        default = {
            'last_run_at': '',
            'last_daily_report_date': '',
            'last_priority_hash': '',
            'last_priority_sent_at': '',
            'last_message': 'IA aguardando primeira execução.',
            'last_error': '',
            'last_summary': {},
            'last_startup_notification_at': '',
        }
        payload = self.db.get_setting('intelligence_status', default) or {}
        merged = dict(default)
        merged.update(payload)
        return merged

    def get_llm_config(self) -> Dict[str, Any]:
        default = {
            'enabled': True,
            'provider': 'auto',
            'model': 'gpt-5.4',
            'max_history_messages': 14,
            'max_context_rows': 6,
            'timeout_seconds': 45,
            'fallback_to_local': True,
        }
        payload = self.db.get_setting('llm_config', default) or {}
        merged = dict(default)
        merged.update(payload)
        return merged

    def get_runtime_status(self) -> Dict[str, Any]:
        cfg = self.get_llm_config()
        provider = str(cfg.get('provider', 'auto')).strip().lower()
        api_key = str(os.getenv('OPENAI_API_KEY', '')).strip()
        openai_ready = bool(OpenAI is not None and api_key)
        mode = 'local_fallback'
        label = 'Modo local inteligente'
        details = 'A IA externa ainda não está configurada. O sistema usa fallback local com foco operacional.'
        runtime_cache = self.db.get_setting('llm_runtime_cache', {}) or {}
        last_error = str(runtime_cache.get('last_error', '') or '').strip()
        if cfg.get('enabled', True) and provider in {'auto', 'openai'} and openai_ready:
            mode = 'openai_live'
            label = f"GPT externo • {cfg.get('model', 'gpt-5.4')}"
            details = 'IA conversacional externa pronta para uso quando houver cota ativa e resposta válida da API.'
            if last_error:
                if 'insufficient_quota' in last_error or '429' in last_error:
                    mode = 'openai_quota_blocked'
                    label = 'GPT sem cota disponível'
                    details = 'A chave foi reconhecida, mas a API está sem cota/crédito disponível. O chat segue em fallback local até a cota voltar.'
                else:
                    mode = 'openai_partial'
                    label = f"GPT com alerta • {cfg.get('model', 'gpt-5.4')}"
                    details = f'Último erro da IA externa: {last_error}'
        elif provider == 'openai' and not openai_ready:
            mode = 'openai_missing_setup'
            label = 'GPT não configurado'
            details = 'Falta instalar o SDK openai e/ou definir a variável OPENAI_API_KEY.'
        channels = self.notifier.get_channel_status()
        return {
            'mode': mode,
            'label': label,
            'details': details,
            'openai_available': openai_ready,
            'provider': provider,
            'model': cfg.get('model', 'gpt-5.4'),
            'channels': channels,
            'last_error': last_error,
        }

    def _can_use_openai(self) -> bool:
        status = self.get_runtime_status()
        return status.get('mode') == 'openai_live'

    def _build_openai_client(self):
        cfg = self.get_llm_config()
        timeout_seconds = int(cfg.get('timeout_seconds', 45) or 45)
        if OpenAI is None:
            raise RuntimeError('SDK openai não instalado no ambiente.')
        api_key = str(os.getenv('OPENAI_API_KEY', '')).strip()
        if not api_key:
            raise RuntimeError('OPENAI_API_KEY não encontrada no ambiente.')
        return OpenAI(api_key=api_key, timeout=timeout_seconds)

    def _update_llm_runtime_cache(self, ok=False, error=''):
        payload = {
            'checked_at': self.db.now_iso(),
            'last_ok': bool(ok),
            'last_error': str(error or '').strip(),
        }
        self.db.set_setting('llm_runtime_cache', payload)
        return payload

    def get_weights(self) -> Dict[str, float]:
        default = {
            'recent_sales': 1.35,
            'medium_sales': 0.90,
            'long_sales': 0.55,
            'trend': 1.10,
            'negative_stock': 22.0,
            'zero_stock': 14.0,
            'coverage_risk': 16.0,
            'oversupply_penalty': 10.0,
            'reversal_penalty': 0.70,
            'production_penalty': 0.18,
        }
        payload = self.db.get_setting('intelligence_weights', default) or {}
        merged = dict(default)
        for key, value in payload.items():
            try:
                merged[key] = float(value)
            except (TypeError, ValueError):
                continue
        return merged

    def get_dashboard(self, limit: int = 6) -> Dict[str, Any]:
        recommendations = self.db.list_latest_recommendations(limit=limit)
        alerts = self.db.list_open_operational_alerts(limit=limit)
        status = self.get_status()
        return {
            'status': status,
            'recommendations': recommendations,
            'alerts': alerts,
            'generated_at': status.get('last_run_at', ''),
        }

    def run_cycle(self, trigger: str = 'manual', send_notifications: bool = True) -> Dict[str, Any]:
        config = self.get_config()
        status = self.get_status()
        if not config.get('enabled', True):
            status.update({
                'last_message': 'Motor de IA desativado por configuração.',
                'last_error': '',
            })
            self.db.set_setting('intelligence_status', status)
            return {'status': 'disabled', 'message': status['last_message'], 'recommendations': [], 'alerts': []}

        try:
            self._evaluate_past_predictions()
            self._tune_weights_from_history()
            metrics = self._fetch_variant_metrics(config)
            recommendations, alerts = self._analyze(metrics, config)
            self.db.replace_active_recommendations(recommendations, MODEL_VERSION)
            self.db.replace_operational_alerts(alerts)
            summary = {
                'recommendation_count': len(recommendations),
                'alert_count': len(alerts),
                'top_priority': recommendations[0]['variant_label'] if recommendations else '',
                'top_score': recommendations[0]['score'] if recommendations else 0,
            }
            status.update(
                {
                    'last_run_at': self.db.now_iso(),
                    'last_message': f'IA executada com {len(recommendations)} recomendação(ões) e {len(alerts)} alerta(s).',
                    'last_error': '',
                    'last_summary': summary,
                }
            )
            self.db.set_setting('intelligence_status', status)
            result = {
                'status': 'success',
                'message': status['last_message'],
                'recommendations': recommendations,
                'alerts': alerts,
                'summary': summary,
            }
            if send_notifications:
                self._maybe_send_priority_notifications(recommendations, alerts, config, status, trigger)
                self._maybe_send_daily_report(config, status)
            return result
        except Exception as exc:
            status.update({'last_run_at': self.db.now_iso(), 'last_error': str(exc), 'last_message': 'Falha ao executar o motor de IA.'})
            self.db.set_setting('intelligence_status', status)
            self.db.log_integration('VertixAI', 'ERROR', 'intelligence_cycle_error', 'Falha ao executar o motor de IA.', {'error': str(exc), 'trigger': trigger})
            return {'status': 'error', 'message': str(exc), 'recommendations': [], 'alerts': []}

    def _fetch_variant_metrics(self, config: Dict[str, Any]) -> List[Dict[str, Any]]:
        now = datetime.now()
        recent_days = int(config.get('recent_window_days', 7) or 7)
        medium_days = int(config.get('medium_window_days', 15) or 15)
        long_days = int(config.get('long_window_days', 30) or 30)
        recent_start = (now - timedelta(days=recent_days)).strftime('%Y-%m-%d %H:%M:%S')
        medium_start = (now - timedelta(days=medium_days)).strftime('%Y-%m-%d %H:%M:%S')
        long_start = (now - timedelta(days=long_days)).strftime('%Y-%m-%d %H:%M:%S')
        with self.db.connection() as conn:
            rows = conn.execute(
                '''
                SELECT
                    v.id AS variant_id,
                    v.reference,
                    v.base_color,
                    v.finish,
                    s.size,
                    COALESCE(s.quantity, 0) AS stock_qty,
                    COALESCE(SUM(CASE WHEN m.movement_type = 'sale' AND COALESCE(m.hidden_from_reports, 0) = 0 AND m.created_at >= ? THEN m.quantity ELSE 0 END), 0) AS sales_recent,
                    COALESCE(SUM(CASE WHEN m.movement_type = 'sale' AND COALESCE(m.hidden_from_reports, 0) = 0 AND m.created_at >= ? THEN m.quantity ELSE 0 END), 0) AS sales_medium,
                    COALESCE(SUM(CASE WHEN m.movement_type = 'sale' AND COALESCE(m.hidden_from_reports, 0) = 0 AND m.created_at >= ? THEN m.quantity ELSE 0 END), 0) AS sales_long,
                    COALESCE(SUM(CASE WHEN m.movement_type = 'production' AND COALESCE(m.hidden_from_reports, 0) = 0 AND m.created_at >= ? THEN m.quantity ELSE 0 END), 0) AS production_long,
                    COALESCE(SUM(CASE WHEN m.movement_type = 'reversal' AND COALESCE(m.hidden_from_reports, 0) = 0 AND m.created_at >= ? THEN m.quantity ELSE 0 END), 0) AS reversals_long,
                    MAX(m.created_at) AS last_movement_at
                FROM product_variants v
                JOIN stock_levels s ON s.variant_id = v.id
                LEFT JOIN movements m ON m.variant_id = v.id AND m.size = s.size
                GROUP BY v.id, v.reference, v.base_color, v.finish, s.size, s.quantity
                ORDER BY v.reference, v.base_color, v.finish, s.size
                ''',
                (recent_start, medium_start, long_start, long_start, long_start),
            ).fetchall()
        result = []
        for row in rows:
            result.append(
                {
                    'variant_id': int(row['variant_id']),
                    'reference': row['reference'],
                    'base_color': row['base_color'],
                    'finish': row['finish'],
                    'size': row['size'],
                    'stock_qty': int(row['stock_qty'] or 0),
                    'sales_recent': int(row['sales_recent'] or 0),
                    'sales_medium': int(row['sales_medium'] or 0),
                    'sales_long': int(row['sales_long'] or 0),
                    'production_long': int(row['production_long'] or 0),
                    'reversals_long': int(row['reversals_long'] or 0),
                    'last_movement_at': row['last_movement_at'] or '',
                    'variant_label': self.db.compose_variant_label(row['reference'], row['base_color'], row['finish']),
                }
            )
        return result

    def _analyze(self, metrics: List[Dict[str, Any]], config: Dict[str, Any]):
        weights = self.get_weights()
        recommendations: List[Dict[str, Any]] = []
        alerts: List[Dict[str, Any]] = []
        target_coverage_days = max(3, int(config.get('target_coverage_days', 7) or 7))
        recent_days = max(1, int(config.get('recent_window_days', 7) or 7))
        medium_days = max(1, int(config.get('medium_window_days', 15) or 15))
        long_days = max(1, int(config.get('long_window_days', 30) or 30))

        for item in metrics:
            stock_qty = item['stock_qty']
            sales_recent = item['sales_recent']
            sales_medium = item['sales_medium']
            sales_long = item['sales_long']
            production_long = item['production_long']
            reversals_long = item['reversals_long']

            if sales_long <= 0 and stock_qty > 0:
                coverage_days = 999.0
            else:
                weighted_daily = max(
                    sales_recent / recent_days,
                    (sales_medium / medium_days) * 0.92,
                    (sales_long / long_days) * 0.85,
                    0.05 if stock_qty <= 0 else 0.0,
                )
                coverage_days = stock_qty / weighted_daily if weighted_daily > 0 else 999.0

            trend_ratio = 1.0
            medium_half = max(sales_medium / max(medium_days / 2.0, 1), 0.01)
            if sales_recent > 0:
                trend_ratio = min(2.2, max(0.4, (sales_recent / recent_days) / medium_half))

            coverage_gap = max(0.0, float(target_coverage_days) - min(coverage_days, float(target_coverage_days)))
            expected_need = max(
                sales_recent,
                int(round((sales_medium / medium_days) * target_coverage_days)),
                int(round((sales_long / long_days) * target_coverage_days * 0.85)),
            )
            safety_stock = 2 if sales_recent >= 4 else 1 if sales_long > 0 else 0
            suggested_quantity = max(0, int(math.ceil(expected_need + safety_stock - stock_qty)))

            score = 0.0
            score += sales_recent * weights['recent_sales']
            score += sales_medium * weights['medium_sales']
            score += sales_long * weights['long_sales']
            score += max(0.0, trend_ratio - 1.0) * 18.0 * weights['trend']
            if stock_qty < 0:
                score += weights['negative_stock'] + abs(stock_qty) * 4.5
            elif stock_qty == 0:
                score += weights['zero_stock']
            if coverage_days <= 2.5:
                score += max(0.0, coverage_gap) * weights['coverage_risk']
            if stock_qty > max(6, expected_need * 2):
                score -= min(24.0, (stock_qty - expected_need) * weights['oversupply_penalty'] / 6.0)
            score -= reversals_long * weights['reversal_penalty']
            score -= max(0, production_long - sales_long) * weights['production_penalty']

            confidence = 54.0
            confidence += min(18.0, sales_long * 1.1)
            confidence += min(10.0, sales_recent * 1.5)
            confidence += min(8.0, max(0.0, trend_ratio - 1.0) * 10.0)
            if stock_qty <= 0:
                confidence += 5.0
            if sales_long <= 0 and stock_qty > 0:
                confidence -= 15.0
            confidence = max(45.0, min(92.0, confidence))

            reasons = []
            if sales_recent > 0:
                reasons.append(f'{sales_recent} par(es) vendidos nos últimos {recent_days} dias')
            if sales_medium > sales_recent:
                reasons.append(f'giro acumulado de {sales_medium} em {medium_days} dias')
            if trend_ratio >= 1.2:
                reasons.append('aceleração recente de saída')
            if stock_qty < 0:
                reasons.append('estoque negativo')
            elif stock_qty == 0:
                reasons.append('estoque zerado')
            elif coverage_days <= 2.5:
                reasons.append(f'cobertura estimada curta de {max(0.0, coverage_days):.1f} dia(s)')
            if reversals_long > 0:
                reasons.append(f'{reversals_long} estorno(s) recente(s) ajustado(s)')
            explanation = '; '.join(reasons[:4]) or 'sem sinais fortes de giro recente'

            urgency = 'alta' if score >= 78 or stock_qty < 0 else 'média' if score >= 62 else 'baixa'
            should_recommend = suggested_quantity > 0 and (score >= 58 or stock_qty <= 0 or sales_recent > 0)
            if should_recommend:
                recommendations.append(
                    {
                        'reference': item['reference'],
                        'base_color': item['base_color'],
                        'finish': item['finish'],
                        'size': item['size'],
                        'variant_label': item['variant_label'],
                        'suggested_quantity': int(suggested_quantity),
                        'score': round(score, 2),
                        'confidence': int(round(confidence)),
                        'explanation': explanation,
                        'urgency': urgency,
                    }
                )

            if stock_qty < 0:
                alerts.append(self._build_alert('negative_stock', 'critical', item, f'Estoque negativo em {item["variant_label"]} • numeração {item["size"]}: {stock_qty}.'))
            elif stock_qty == 0 and sales_medium > 0:
                alerts.append(self._build_alert('stockout_risk', 'high', item, f'Estoque zerado com giro recente em {item["variant_label"]} • numeração {item["size"]}.'))
            elif coverage_days <= 2 and sales_recent > 0:
                alerts.append(self._build_alert('coverage_risk', 'high', item, f'Cobertura crítica estimada em {coverage_days:.1f} dia(s) para {item["variant_label"]} • numeração {item["size"]}.'))
            elif stock_qty > max(10, expected_need * 3) and sales_long <= 2:
                alerts.append(self._build_alert('oversupply', 'medium', item, f'Produção acima da demanda observada em {item["variant_label"]} • numeração {item["size"]}.'))

        integration = self.db.get_integration_status()
        if integration.get('state') in {'error', 'partial'}:
            alerts.append(
                {
                    'alert_type': 'integration_issue',
                    'severity': 'high' if integration.get('state') == 'error' else 'medium',
                    'reference': '',
                    'base_color': '',
                    'finish': '',
                    'size': '',
                    'message': f'Integração UpSeller com estado {integration.get("state")}: {integration.get("message", "sem detalhes")}',
                }
            )

        recommendations.sort(key=lambda row: (row['score'], row['confidence'], row['suggested_quantity']), reverse=True)
        alerts = self._deduplicate_alerts(alerts)
        return recommendations[:20], alerts[:30]

    def _build_alert(self, alert_type: str, severity: str, item: Dict[str, Any], message: str) -> Dict[str, Any]:
        return {
            'alert_type': alert_type,
            'severity': severity,
            'reference': item.get('reference', ''),
            'base_color': item.get('base_color', ''),
            'finish': item.get('finish', ''),
            'size': item.get('size', ''),
            'message': message,
        }

    def _deduplicate_alerts(self, alerts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        seen = set()
        result = []
        rank = {'critical': 4, 'high': 3, 'medium': 2, 'low': 1}
        alerts.sort(key=lambda row: rank.get(row['severity'], 0), reverse=True)
        for item in alerts:
            key = (item['alert_type'], item.get('reference', ''), item.get('base_color', ''), item.get('finish', ''), item.get('size', ''))
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result

    def _evaluate_past_predictions(self):
        with self.db.connection() as conn:
            rows = conn.execute(
                '''
                SELECT r.id, r.reference, r.base_color, r.finish, r.size, r.suggested_quantity, r.created_at
                FROM production_recommendations r
                LEFT JOIN forecast_accuracy a ON a.recommendation_id = r.id
                WHERE a.id IS NULL
                  AND r.created_at <= datetime('now', '-48 hours')
                ORDER BY r.id ASC
                LIMIT 80
                '''
            ).fetchall()
            for row in rows:
                start = row['created_at']
                end_dt = datetime.strptime(start, '%Y-%m-%d %H:%M:%S') + timedelta(days=2)
                end = end_dt.strftime('%Y-%m-%d %H:%M:%S')
                actual_sales = conn.execute(
                    '''
                    SELECT COALESCE(SUM(m.quantity), 0) AS total
                    FROM movements m
                    JOIN product_variants v ON v.id = m.variant_id
                    WHERE m.movement_type = 'sale'
                      AND m.created_at > ?
                      AND m.created_at <= ?
                      AND v.reference = ?
                      AND v.base_color = ?
                      AND v.finish = ?
                      AND m.size = ?
                    ''',
                    (start, end, row['reference'], row['base_color'], row['finish'], row['size']),
                ).fetchone()['total'] or 0
                predicted = int(row['suggested_quantity'] or 0)
                diff = abs(int(actual_sales) - predicted)
                adherence = 100.0 if max(predicted, int(actual_sales), 1) == 0 else max(0.0, 100.0 - (diff / max(predicted, int(actual_sales), 1)) * 100.0)
                conn.execute(
                    '''
                    INSERT INTO forecast_accuracy (
                        recommendation_id, evaluated_at, predicted_quantity, actual_quantity,
                        absolute_error, adherence_percent, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ''',
                    (
                        row['id'],
                        self.db.now_iso(),
                        predicted,
                        int(actual_sales),
                        diff,
                        round(adherence, 2),
                        'Avaliação automática em janela de 48 horas.',
                    ),
                )

    def _tune_weights_from_history(self):
        with self.db.connection() as conn:
            rows = conn.execute(
                '''
                SELECT predicted_quantity, actual_quantity, adherence_percent
                FROM forecast_accuracy
                ORDER BY id DESC
                LIMIT 30
                '''
            ).fetchall()
        if not rows:
            return
        weights = self.get_weights()
        under = 0
        over = 0
        adherence_sum = 0.0
        for row in rows:
            predicted = int(row['predicted_quantity'] or 0)
            actual = int(row['actual_quantity'] or 0)
            adherence_sum += float(row['adherence_percent'] or 0.0)
            if actual > predicted:
                under += actual - predicted
            elif predicted > actual:
                over += predicted - actual
        avg_adherence = adherence_sum / max(len(rows), 1)
        if under > over + 6:
            weights['coverage_risk'] = min(28.0, weights['coverage_risk'] + 0.6)
            weights['recent_sales'] = min(1.9, weights['recent_sales'] + 0.04)
        elif over > under + 6:
            weights['oversupply_penalty'] = min(16.0, weights['oversupply_penalty'] + 0.5)
            weights['recent_sales'] = max(0.9, weights['recent_sales'] - 0.03)
        if avg_adherence >= 78:
            weights['trend'] = min(1.4, weights['trend'] + 0.01)
        elif avg_adherence < 60:
            weights['trend'] = max(0.8, weights['trend'] - 0.02)
        self.db.set_setting('intelligence_weights', weights)

    def _maybe_send_priority_notifications(self, recommendations, alerts, config, status, trigger):
        top = recommendations[: int(config.get('max_priority_notifications_per_run', 3) or 3)]
        urgent_alerts = [item for item in alerts if item.get('severity') in {'critical', 'high'}][:3]
        if not top and not urgent_alerts:
            return
        lines = ['Prioridades da IA de estoque:']
        for item in top:
            lines.append(
                f"• {item['variant_label']} / {item['size']} → fabricar {item['suggested_quantity']} par(es) | confiança {item['confidence']}% | score {item['score']:.1f}"
            )
        for item in urgent_alerts:
            lines.append(f"• ALERTA {item['severity'].upper()}: {item['message']}")
        payload = '\n'.join(lines)
        payload_hash = hashlib.sha256(payload.encode('utf-8')).hexdigest()
        cooldown_minutes = int(config.get('notification_cooldown_minutes', 180) or 180)
        last_sent_at = status.get('last_priority_sent_at', '')
        last_hash = status.get('last_priority_hash', '')
        if payload_hash == last_hash and self._is_within_cooldown(last_sent_at, cooldown_minutes):
            return
        subject = 'Prioridades do estoque - Vertix AI'
        self.notifier.send_priority_bundle(subject, payload)
        status['last_priority_hash'] = payload_hash
        status['last_priority_sent_at'] = self.db.now_iso()
        self.db.set_setting('intelligence_status', status)
        self.db.log_integration('VertixAI', 'INFO', 'priority_notification_sent', 'Prioridades enviadas automaticamente.', {'trigger': trigger, 'top_items': len(top), 'alerts': len(urgent_alerts)})

    def _maybe_send_daily_report(self, config, status):
        now = datetime.now()
        target_hour = int(config.get('daily_report_hour', 20) or 20)
        target_minute = int(config.get('daily_report_minute', 0) or 0)
        today = now.date().isoformat()
        if now.hour < target_hour or (now.hour == target_hour and now.minute < target_minute):
            return
        if status.get('last_daily_report_date') == today:
            return
        report = self.build_daily_report(today)
        subject = f'Relatório diário da fábrica - {datetime.strptime(today, "%Y-%m-%d").strftime("%d/%m/%Y")}'
        email_ok = self.notifier.send_email(subject, report['email_body'])
        whatsapp_ok = self.notifier.send_whatsapp(report['whatsapp_body'], message_type='daily_report')
        status['last_daily_report_date'] = today
        self.db.set_setting('intelligence_status', status)
        self.db.log_integration('VertixAI', 'INFO', 'daily_report_sent', 'Relatório diário da IA processado.', {'email_ok': email_ok, 'whatsapp_ok': whatsapp_ok, 'date': today})

    def build_daily_report(self, day_value: str | None = None) -> Dict[str, str]:
        day_value = day_value or self.db.today_iso()
        produced = self.db.get_report_rows('production', day_value, day_value)
        sold = self.db.get_report_rows('sales', day_value, day_value)
        recommendations = self.db.list_latest_recommendations(limit=5)
        alerts = self.db.list_open_operational_alerts(limit=8)

        produced_total = sum(int(row['quantity']) for row in produced)
        sold_total = sum(int(row['quantity']) for row in sold)
        produced_lines = self._summarize_rows(produced, label_field='variant_label')
        sold_lines = self._summarize_rows(sold, label_field='variant_label')

        negative_alerts = [item for item in alerts if item['alert_type'] == 'negative_stock']
        rupture_alerts = [item for item in alerts if item['alert_type'] in {'stockout_risk', 'coverage_risk'}]

        email_parts = [
            f'Relatório diário da fábrica - {self._format_human_date(day_value)}',
            '',
            f'Produzido no dia: {produced_total} pares',
            f'Vendido no dia: {sold_total} pares',
            '',
            'Fabricação do dia:',
            *(produced_lines or ['- Nenhuma produção registrada no dia.']),
            '',
            'Saídas do dia:',
            *(sold_lines or ['- Nenhuma saída registrada no dia.']),
            '',
            'Prioridades definidas pela IA:',
        ]
        if recommendations:
            for item in recommendations:
                email_parts.append(
                    f"- {item['variant_label']} / {item['size']}: fabricar {item['suggested_quantity']} par(es) | confiança {item['confidence']}% | motivo: {item['explanation']}"
                )
        else:
            email_parts.append('- Nenhuma prioridade crítica identificada.')
        email_parts.extend(['', 'Estoque negativo:'])
        if negative_alerts:
            for item in negative_alerts:
                email_parts.append(f"- {item['message']}")
        else:
            email_parts.append('- Nenhum item negativo no momento.')
        email_parts.extend(['', 'Risco de ruptura:'])
        if rupture_alerts:
            for item in rupture_alerts:
                email_parts.append(f"- {item['message']}")
        else:
            email_parts.append('- Nenhum risco crítico de ruptura identificado.')

        whatsapp_lines = [
            f'Relatório diário {self._format_human_date(day_value)}',
            f'Produção: {produced_total} pares',
            f'Vendas: {sold_total} pares',
        ]
        if recommendations:
            whatsapp_lines.append('Prioridades:')
            for item in recommendations[:3]:
                whatsapp_lines.append(f"• {item['variant_label']} / {item['size']} → {item['suggested_quantity']} par(es) ({item['confidence']}%)")
        if negative_alerts:
            whatsapp_lines.append('Estoque negativo:')
            for item in negative_alerts[:3]:
                whatsapp_lines.append(f"• {item['variant_label']} / {item['size']}")

        return {
            'email_body': '\n'.join(email_parts),
            'whatsapp_body': '\n'.join(whatsapp_lines),
        }


    def send_activation_message(self, reason: str = 'app_start', warmup: Dict[str, Any] | None = None) -> Dict[str, Any]:
        status = self.get_status()
        summary = status.get('last_summary') or {}
        recommendations = self.db.list_latest_recommendations(limit=3)
        alerts = self.db.list_open_operational_alerts(limit=3)
        runtime = self.get_runtime_status()
        channel_status = runtime.get('channels', {}) or {}
        email_ready = bool(channel_status.get('email', {}).get('ready'))
        whatsapp_ready = bool(channel_status.get('whatsapp', {}).get('ready'))

        last_run_at = status.get('last_run_at') or 'ainda não executado'
        top_priority = summary.get('top_priority') or (recommendations[0]['variant_label'] if recommendations else 'nenhuma prioridade crítica no momento')
        recommendation_count = int(summary.get('recommendation_count') or len(recommendations))
        alert_count = int(summary.get('alert_count') or len(alerts))

        lines = [
            'VERTIX INTELIGENCE • inicialização concluída.',
            f'Aplicativo iniciado em {self.db.now_iso()}.',
            f"Modo da iTeligence Michelle: {runtime.get('label', 'modo desconhecido')}.",
            'Monitoramento operacional da fábrica em execução.',
            f'Última análise registrada: {last_run_at}.',
            f'Recomendações ativas: {recommendation_count}.',
            f'Alertas operacionais abertos: {alert_count}.',
            f'Top prioridade atual: {top_priority}.',
            f"Canal de e-mail: {'pronto' if email_ready else 'pendente de configuração'}.",
            f"Canal de WhatsApp: {'pronto' if whatsapp_ready else 'pendente de configuração'}.",
        ]
        if warmup and warmup.get('status') == 'success':
            lines.append(f"Aquecimento da IA concluído: {warmup.get('message', 'ok')}")
        body = '\n'.join(lines)
        subject = 'VERTIX • iTeligence Michelle ativada'

        email_ok = self.notifier.send_email(subject, body)
        whatsapp_ok = self.notifier.send_whatsapp(body, message_type='startup_activation')

        status['last_startup_notification_at'] = self.db.now_iso()
        self.db.set_setting('intelligence_status', status)
        self.db.log_integration(
            'VertixAI',
            'INFO',
            'startup_activation_processed',
            'Notificação de ativação da IA processada.',
            {
                'reason': reason,
                'runtime_mode': runtime.get('mode'),
                'email_ready': email_ready,
                'whatsapp_ready': whatsapp_ready,
                'email_ok': email_ok,
                'whatsapp_ok': whatsapp_ok,
                'recommendation_count': recommendation_count,
                'alert_count': alert_count,
            },
        )
        return {
            'status': 'success' if (email_ok or whatsapp_ok) else ('configured' if (email_ready or whatsapp_ready) else 'skipped'),
            'message': body,
            'email_ok': email_ok,
            'whatsapp_ok': whatsapp_ok,
            'email_ready': email_ready,
            'whatsapp_ready': whatsapp_ready,
            'runtime': runtime,
        }

    def ask_operational_chat(self, question: str, context: Dict[str, Any] | None = None) -> Dict[str, Any]:
        question = ' '.join(str(question or '').split())
        context = dict(context or {})
        if not question:
            answer = 'Digite uma pergunta livre. Posso conversar de forma geral e, quando o tema envolver a fábrica, uso os dados reais do sistema para responder.'
            response = {'status': 'empty', 'blocked': False, 'topic': 'help', 'answer': answer}
            self.db.log_ai_chat_message('assistant', answer, {'topic': 'help', 'empty': True})
            return response

        status = self.get_status()
        if not status.get('last_run_at'):
            self.run_cycle(trigger='chat_bootstrap', send_notifications=False)

        self.db.log_ai_chat_message('user', question, {'context': context})
        response = None
        if self._can_use_openai():
            try:
                response = self._build_llm_chat_response(question, context)
            except Exception as exc:
                self.db.log_integration('VertixAI', 'ERROR', 'llm_chat_error', 'Falha na IA externa; fallback local ativado.', {'error': str(exc)})
        if response is None:
            response = self._build_local_chat_response(question, context)
        self.db.log_ai_chat_message('assistant', response['answer'], {'topic': response.get('topic', ''), 'blocked': response.get('blocked', False), 'runtime_mode': response.get('runtime_mode', '')})
        return response

    def _build_llm_chat_response(self, question: str, context: Dict[str, Any]) -> Dict[str, Any]:
        client = self._build_openai_client()
        cfg = self.get_llm_config()
        messages = self._build_openai_messages(question, context, history_limit=int(cfg.get('max_history_messages', 14) or 14))
        try:
            response = client.responses.create(
                model=str(cfg.get('model', 'gpt-5.4')).strip() or 'gpt-5.4',
                input=messages,
                truncation='auto',
            )
        except Exception as exc:
            self._update_llm_runtime_cache(ok=False, error=str(exc))
            raise
        answer = ' '.join(str(response.output_text or '').split()).strip()
        if not answer:
            self._update_llm_runtime_cache(ok=False, error='A IA externa não retornou texto utilizável.')
            raise RuntimeError('A IA externa não retornou texto utilizável.')
        self._update_llm_runtime_cache(ok=True, error='')
        return {'status': 'ok', 'blocked': False, 'topic': 'llm', 'runtime_mode': 'openai_live', 'answer': answer}

    def _build_openai_messages(self, question: str, context: Dict[str, Any], history_limit: int = 14) -> List[Dict[str, Any]]:
        history = self.db.list_ai_chat_messages(limit=max(4, history_limit))
        operational_context = self._build_operational_context_bundle(question, context)
        developer_prompt = (
            'Você é a iTeligence Michelle, assistente premium do sistema VERTIX INTELIGENCE. '
            'Fale sempre em português do Brasil, com tom amigável, profissional, claro, objetivo e inteligente. '
            'Você pode conversar de forma ampla, mas quando o tema envolver a fábrica, o sistema, estoque, produção, UpSeller, vendas, prioridades, lixeira, restauração, relatórios ou item selecionado, trate o contexto operacional fornecido como sua fonte principal. '
            'Nunca invente números do sistema. Quando um dado não estiver no contexto, diga isso com clareza. '
            'Explique o raciocínio de forma útil e com continuidade natural, evitando respostas vagas. '
            'Quando o usuário perguntar o que deve produzir, entregue prioridades concretas com referência, cor base, acabamento, numeração, quantidade sugerida e justificativa. '
            'Quando o usuário perguntar sobre algo apagado, lixeira ou restauração, use os lançamentos apagados fornecidos no contexto e explique o impacto operacional com cuidado.'
        )
        messages: List[Dict[str, Any]] = [
            {'role': 'developer', 'content': [{'type': 'input_text', 'text': developer_prompt}]},
            {'role': 'developer', 'content': [{'type': 'input_text', 'text': operational_context}]},
        ]
        for item in history[-max(0, history_limit):]:
            role = 'assistant' if str(item.get('role')) == 'assistant' else 'user'
            content = str(item.get('content', '') or '').strip()
            if not content:
                continue
            messages.append({'role': role, 'content': [{'type': 'input_text', 'text': content}]})
        if not history or str(history[-1].get('content', '') or '').strip() != question:
            messages.append({'role': 'user', 'content': [{'type': 'input_text', 'text': question}]})
        return messages

    def _build_operational_context_bundle(self, question: str, context: Dict[str, Any]) -> str:
        metrics = self.db.get_dashboard_metrics()
        recommendations = self.db.list_latest_recommendations(limit=int(self.get_llm_config().get('max_context_rows', 6) or 6))
        alerts = self.db.list_open_operational_alerts(limit=int(self.get_llm_config().get('max_context_rows', 6) or 6))
        recent_sales = self.db.list_recent_movement_batches('sale', limit=6)
        recent_production = self.db.list_recent_movement_batches('production', limit=6)
        deleted_production = self.db.list_deleted_production_batches(limit=4)
        integration = self.db.get_integration_status()
        selection = dict(context.get('selection') or {})
        active_module = str(context.get('active_module') or '').strip()
        admin_mode = bool(context.get('admin_mode', False))
        current_user = dict(context.get('current_user') or {})
        variant_snapshot = None
        if selection.get('reference') and selection.get('base_color'):
            variant_snapshot = self.db.get_variant_snapshot(selection.get('reference'), selection.get('base_color'), selection.get('finish', ''))
        lines = [
            'CONTEXTO OPERACIONAL ATUAL',
            f"Módulo ativo: {active_module or 'não informado'}",
            f"Modo Carvalho: {'ativo' if admin_mode else 'inativo'}",
            f"Usuário atual: {current_user.get('display_name') or current_user.get('username') or 'não informado'}",
            f"Estoque total: {metrics.get('stock_total', 0)} pares",
            f"Produção hoje: {metrics.get('production_today', 0)} pares",
            f"Saídas hoje: {metrics.get('sales_today', 0)} pares",
            f"Itens negativos: {metrics.get('negative_sizes', 0)}",
            f"Itens zerados: {metrics.get('zero_sizes', 0)}",
            f"Integração UpSeller: estado={integration.get('state', 'desconhecido')} | mensagem={integration.get('message', 'sem detalhes')}",
            '',
            'PRIORIDADES DE FABRICAÇÃO',
        ]
        if recommendations:
            for item in recommendations:
                lines.append(
                    f"- {item['variant_label']} | numeração {item['size']} | produzir {item['suggested_quantity']} | confiança {item['confidence']}% | score {item['score']:.1f} | motivo {item['explanation']}"
                )
        else:
            lines.append('- Sem prioridades críticas registradas.')
        lines.extend(['', 'ALERTAS OPERACIONAIS'])
        if alerts:
            for item in alerts:
                lines.append(f"- {item['severity'].upper()} | {item['message']}")
        else:
            lines.append('- Sem alertas operacionais abertos.')
        lines.extend(['', 'ÚLTIMAS SAÍDAS'])
        if recent_sales:
            for row in recent_sales:
                lines.append(f"- {row['created_at']} | {row['formatted_line']}")
        else:
            lines.append('- Sem saídas recentes.')
        lines.extend(['', 'ÚLTIMAS PRODUÇÕES'])
        if recent_production:
            for row in recent_production:
                lines.append(f"- {row['created_at']} | {row['formatted_line']}")
        else:
            lines.append('- Sem produções recentes.')
        lines.extend(['', 'PRODUÇÕES APAGADAS (visível para IA/admin)'])
        if deleted_production:
            for row in deleted_production:
                lines.append(f"- {row['deleted_at']} | {row['formatted_line']} | apagado por {row.get('deleted_by', '-')}")
        else:
            lines.append('- Sem lançamentos apagados recentemente.')
        if variant_snapshot:
            matrix = variant_snapshot.get('matrix', {}) or {}
            lines.extend(['', 'ITEM SELECIONADO'])
            lines.append(f"- {variant_snapshot.get('variant_label')} | total {variant_snapshot.get('total_pairs', 0)} pares | grade {', '.join(f'{size}:{matrix.get(size, 0)}' for size in sorted(matrix.keys()))}")
        lines.extend(['', f'Pergunta atual do usuário: {question}'])
        return '\n'.join(lines)

    def _build_local_chat_response(self, question: str, context: Dict[str, Any]) -> Dict[str, Any]:
        normalized = self._normalize_text(question)
        selection = context.get('selection') or {}
        metrics = self.db.get_dashboard_metrics()
        recommendations = self.db.list_latest_recommendations(limit=5)
        alerts = self.db.list_open_operational_alerts(limit=6)
        recent_sales = self.db.list_recent_movements('sale', limit=8)
        recent_production = self.db.list_recent_movements('production', limit=8)
        deleted_production = self.db.list_deleted_production_batches(limit=6)
        integration = self.db.get_integration_status()
        variant = self._resolve_variant_context(question, selection)

        if variant and (
            self._contains_any(normalized, ['esse item', 'essa referencia', 'essa referência', 'esse produto', 'referencia', 'referência', 'cor', 'acabamento', 'numeracao', 'numeração', 'saldo', 'estoque'])
            or bool(selection.get('reference'))
        ):
            snapshot = self.db.get_variant_snapshot(variant['reference'], variant['base_color'], variant.get('finish', ''))
            answer = self._build_variant_snapshot_answer(snapshot)
            return {'status': 'ok', 'blocked': False, 'topic': 'variant_snapshot', 'runtime_mode': 'local_fallback', 'answer': answer}

        if self._contains_any(normalized, ['o que fabricar', 'o que devo fabricar', 'fabricar', 'produzir', 'prioridade', 'prioridades', 'reposicao', 'reposição', 'evitar quebra', 'quebra de estoque']):
            answer = self._build_recommendation_answer(recommendations, alerts)
            return {'status': 'ok', 'blocked': False, 'topic': 'recommendations', 'runtime_mode': 'local_fallback', 'answer': answer}

        if self._contains_any(normalized, ['critico', 'crítico', 'negativo', 'zerado', 'ruptura', 'alerta', 'alertas', 'risco']):
            answer = self._build_alert_answer(alerts)
            return {'status': 'ok', 'blocked': False, 'topic': 'alerts', 'runtime_mode': 'local_fallback', 'answer': answer}

        if self._contains_any(normalized, ['venda', 'vendas', 'saida', 'saída', 'saiu hoje', 'vendido hoje']):
            answer = self._build_sales_answer(metrics, recent_sales)
            return {'status': 'ok', 'blocked': False, 'topic': 'sales', 'runtime_mode': 'local_fallback', 'answer': answer}

        if self._contains_any(normalized, ['producao', 'produção', 'fabricado hoje', 'produzido hoje', 'entrada']):
            answer = self._build_production_answer(metrics, recent_production)
            return {'status': 'ok', 'blocked': False, 'topic': 'production', 'runtime_mode': 'local_fallback', 'answer': answer}

        if self._contains_any(normalized, ['upseller', 'integracao', 'integração', 'sincronizacao', 'sincronização', 'conexao', 'conexão']):
            answer = self._build_integration_answer(integration)
            return {'status': 'ok', 'blocked': False, 'topic': 'integration', 'runtime_mode': 'local_enhanced', 'answer': answer}

        if self._contains_any(normalized, ['lixeira', 'apagado', 'apagados', 'removido', 'removidos', 'restaurar', 'restaure', 'restore']):
            answer = self._build_deleted_production_answer(deleted_production)
            return {'status': 'ok', 'blocked': False, 'topic': 'trash', 'runtime_mode': 'local_enhanced', 'answer': answer}

        if self._contains_any(normalized, ['melhoria', 'melhorias', 'otimizar', 'eficiencia', 'eficiência', 'plano']):
            answer = self._build_improvement_answer(recommendations, alerts, metrics)
            return {'status': 'ok', 'blocked': False, 'topic': 'improvements', 'runtime_mode': 'local_enhanced', 'answer': answer}

        if self._contains_any(normalized, ['oi', 'ola', 'olá', 'bom dia', 'boa tarde', 'boa noite', 'quem e voce', 'quem é você', 'ajuda']):
            answer = self._build_general_factory_help(metrics, recommendations, alerts, integration, deleted_production)
            return {'status': 'ok', 'blocked': False, 'topic': 'help', 'runtime_mode': 'local_enhanced', 'answer': answer}

        if self._is_factory_topic(normalized, bool(selection.get('reference'))):
            answer = self._build_chat_summary(metrics, recommendations, alerts, integration)
            return {'status': 'ok', 'blocked': False, 'topic': 'summary', 'runtime_mode': 'local_enhanced', 'answer': answer}

        answer = (
            'No momento a IA externa ainda não está conectada, então estou operando em modo local. '
            'Consigo te responder muito bem sobre o sistema, estoque, produção, saídas e prioridades da fábrica. '
            'Para conversas livres em nível ChatGPT, instale o SDK openai e configure a variável OPENAI_API_KEY.'
        )
        return {'status': 'ok', 'blocked': False, 'topic': 'general_fallback', 'runtime_mode': 'local_fallback', 'answer': answer}

    def _normalize_text(self, value: str) -> str:
        value = str(value or '').lower()
        translate = str.maketrans('áàâãéêíóôõúç', 'aaaaeeiooouc')
        return value.translate(translate)

    def _contains_any(self, text: str, options: List[str]) -> bool:
        return any(option in text for option in options)

    def _is_factory_topic(self, normalized_question: str, has_selection: bool = False) -> bool:
        if has_selection:
            return True
        allowed = [
            'estoque', 'producao', 'fabricar', 'fabrica', 'saida', 'venda', 'upseller', 'referencia',
            'cor', 'acabamento', 'numeracao', 'numero', 'tamanho', 'alerta', 'ruptura', 'prioridade',
            'reposicao', 'ia', 'michelle', 'relatorio', 'resumo', 'operacional', 'saldo', 'item', 'itens', 'giro', 'cobertura', 'negativo', 'zerado',
        ]
        greetings = ['oi', 'ola', 'bom dia', 'boa tarde', 'boa noite', 'ajuda']
        return self._contains_any(normalized_question, allowed + greetings)

    def _resolve_variant_context(self, question: str, selection: Dict[str, Any]) -> Dict[str, Any] | None:
        reference = str(selection.get('reference', '') or '').strip().upper()
        base_color = str(selection.get('base_color', '') or '').strip()
        finish = str(selection.get('finish', '') or '').strip()
        if reference and base_color:
            return {'reference': reference, 'base_color': base_color, 'finish': finish}
        matches = re.findall(r'[A-Za-z]{1,5}-?\d{2,6}', question or '')
        references = {item.upper() for item in self.db.list_references()}
        for candidate in matches:
            normalized = candidate.upper()
            if normalized in references:
                return {'reference': normalized, 'base_color': '', 'finish': ''}
        return None

    def _build_chat_summary(self, metrics, recommendations, alerts, integration) -> str:
        lines = [
            f"Panorama atual: estoque total em {metrics['stock_total']} pares, produção hoje em {metrics['production_today']} e saídas hoje em {metrics['sales_today']}.",
            f"Itens críticos agora: {int(metrics.get('negative_sizes', 0)) + int(metrics.get('zero_sizes', 0))}.",
        ]
        if recommendations:
            top = recommendations[0]
            lines.append(
                f"Maior prioridade de fabricação: {top['variant_label']} / {top['size']} → produzir {top['suggested_quantity']} par(es), confiança {top['confidence']}%, motivo: {top['explanation']}."
            )
        else:
            lines.append('No momento não há recomendação crítica registrada pela IA.')
        if alerts:
            lines.append(f"Alertas abertos: {len(alerts)}. O mais grave: {alerts[0]['message']}")
        lines.append(f"Integração UpSeller: estado {integration.get('state', 'desconhecido')}.")
        return '\n'.join(lines)

    def _build_variant_snapshot_answer(self, snapshot: Dict[str, Any]) -> str:
        label = snapshot.get('variant_label') or 'Item selecionado'
        matrix = snapshot.get('matrix', {}) or {}
        sizes = ', '.join(f"{size}: {matrix.get(size, 0)}" for size in sorted(matrix.keys()))
        negatives = snapshot.get('negative_sizes', []) or []
        lines = [
            f"Saldo atual de {label}: total de {snapshot.get('total_pairs', 0)} par(es).",
            f"Grade por numeração: {sizes}.",
            f"Produção hoje: {snapshot.get('produced_today', 0)} | Saídas hoje: {snapshot.get('sold_today', 0)} | Estornos hoje: {snapshot.get('reversed_today', 0)}.",
        ]
        if negatives:
            lines.append(f"Atenção: há saldo negativo nas numerações {', '.join(negatives)}.")
        return '\n'.join(lines)

    def _build_recommendation_answer(self, recommendations, alerts) -> str:
        if not recommendations:
            return 'No momento não encontrei recomendação forte de fabricação. O cenário está sem prioridade crítica ativa.'
        lines = ['Prioridades objetivas de fabricação agora:']
        for item in recommendations[:4]:
            lines.append(
                f"• {item['variant_label']} / {item['size']} → fabricar {item['suggested_quantity']} par(es), confiança {item['confidence']}%, score {item['score']:.1f}. Motivo: {item['explanation']}."
            )
        if alerts:
            lines.append(f"Atenção complementar: {alerts[0]['message']}")
        return '\n'.join(lines)

    def _build_alert_answer(self, alerts) -> str:
        if not alerts:
            return 'Nenhum alerta operacional crítico está aberto agora.'
        lines = ['Alertas operacionais ativos:']
        for item in alerts[:5]:
            lines.append(f"• {item['severity'].upper()}: {item['message']}")
        return '\n'.join(lines)

    def _build_sales_answer(self, metrics, recent_sales) -> str:
        lines = [f"Saídas registradas hoje: {metrics['sales_today']} par(es)."]
        if recent_sales:
            lines.append('Últimas saídas relevantes:')
            for row in recent_sales[:4]:
                lines.append(f"• {row['variant_label']} / {row['size']} → {row['quantity']} par(es) em {row['created_at']}")
        else:
            lines.append('Ainda não há saídas recentes registradas.')
        return '\n'.join(lines)

    def _build_production_answer(self, metrics, recent_production) -> str:
        lines = [f"Produção registrada hoje: {metrics['production_today']} par(es)."]
        if recent_production:
            lines.append('Últimas entradas de produção:')
            for row in recent_production[:4]:
                lines.append(f"• {row['variant_label']} / {row['size']} → {row['quantity']} par(es) em {row['created_at']}")
        else:
            lines.append('Ainda não há lançamentos de produção recentes.')
        return '\n'.join(lines)

    def _build_integration_answer(self, integration) -> str:
        return (
            f"Status da integração UpSeller: {integration.get('state', 'desconhecido')}. "
            f"Mensagem: {integration.get('message', 'sem detalhes')}. "
            f"Aplicados: {integration.get('imported_records', 0)} | Duplicados: {integration.get('duplicated_records', 0)} | Estornos: {integration.get('reversed_records', 0)} | Erros: {integration.get('error_count', 0)}."
        )

    def _build_improvement_answer(self, recommendations, alerts, metrics) -> str:
        actions = []
        if recommendations:
            top = recommendations[0]
            actions.append(
                f"1. Priorize {top['variant_label']} / {top['size']} com produção sugerida de {top['suggested_quantity']} par(es)."
            )
        if alerts:
            actions.append(f"2. Trate primeiro o alerta mais grave: {alerts[0]['message']}")
        if int(metrics.get('zero_sizes', 0)) > 0:
            actions.append('3. Reponha primeiro os tamanhos zerados com giro recente para reduzir risco de ruptura.')
        if not actions:
            actions.append('1. O cenário está estável, então mantenha monitoramento e revise apenas itens com menor cobertura.')
        return '\n'.join(actions)


    def _build_general_factory_help(self, metrics, recommendations, alerts, integration, deleted_production) -> str:
        lines = [
            'Posso te ajudar de forma objetiva com o que está acontecendo na fábrica agora.',
            f"Estoque total: {metrics.get('stock_total', 0)} par(es). Produção hoje: {metrics.get('production_today', 0)}. Saídas hoje: {metrics.get('sales_today', 0)}.",
            f"Integração UpSeller: {integration.get('state', 'desconhecido')} — {integration.get('message', 'sem detalhes')}",
        ]
        if recommendations:
            top = recommendations[0]
            lines.append(
                f"Maior prioridade no momento: {top['variant_label']} / {top['size']} → produzir {top['suggested_quantity']} par(es), confiança {top['confidence']}%."
            )
        if alerts:
            lines.append(f"Alerta principal: {alerts[0]['message']}")
        if deleted_production:
            lines.append(f"Lixeira de produção: {len(deleted_production)} lançamento(s) apagado(s) disponível(is) para restauração.")
        lines.append('Você pode me perguntar sobre estoque, produção, saídas, prioridades, integração, relatórios e lixeira.')
        return '\\n'.join(lines)

    def _build_deleted_production_answer(self, deleted_production) -> str:
        if not deleted_production:
            return 'A lixeira de produções está vazia no momento.'
        lines = ['Lançamentos apagados disponíveis na lixeira:']
        for row in deleted_production[:5]:
            total_label = row.get('total_label') or f"{row.get('total_pairs', 0)} pares"
            deleted_by = row.get('deleted_by') or '-'
            deleted_at = row.get('deleted_at') or '-'
            lines.append(
                f"• {row.get('variant_label', 'Item')} | {total_label} | apagado em {deleted_at} por {deleted_by}."
            )
        lines.append('Se quiser, posso te orientar sobre impacto operacional, restauração ou necessidade de refabricação desses lotes.')
        return '\\n'.join(lines)

    def _summarize_rows(self, rows: List[Dict[str, Any]], label_field: str = 'variant_label') -> List[str]:
        grouped = defaultdict(int)
        for row in rows:
            label = f"{row.get(label_field) or row.get('reference', '')} / {row.get('size', '')}"
            grouped[label] += int(row.get('quantity') or 0)
        result = []
        for label, total in sorted(grouped.items(), key=lambda item: (-item[1], item[0])):
            result.append(f'- {label}: {total} par(es)')
        return result

    def _is_within_cooldown(self, last_sent_at: str, cooldown_minutes: int) -> bool:
        if not last_sent_at:
            return False
        try:
            dt = datetime.strptime(last_sent_at, '%Y-%m-%d %H:%M:%S')
        except Exception:
            return False
        return datetime.now() - dt <= timedelta(minutes=max(1, cooldown_minutes))

    def _format_human_date(self, iso_date: str) -> str:
        try:
            return datetime.strptime(iso_date, '%Y-%m-%d').strftime('%d/%m/%Y')
        except Exception:
            return iso_date