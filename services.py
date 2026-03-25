from __future__ import annotations

import os
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from database import ALLOWED_SIZES, COLOR_FINISH_MAP, FULL_SHEET_DEFAULT, BASE_DIR, Database
from notifier import NotificationService
from ai_engine import InventoryAIEngine
from upseller_integration import UpSellerIntegrationService

try:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
except ImportError:  # pragma: no cover - dependência opcional documentada ao usuário.
    SimpleDocTemplate = None


EXPORT_DIR = BASE_DIR / 'exports' / 'relatorios'


class InventoryService:
    def __init__(self):
        self.db = Database()
        self.upseller = UpSellerIntegrationService(self.db)
        self.notifier = NotificationService(self.db)
        self.ai = InventoryAIEngine(self.db, self.notifier)

    def authenticate(self, username, password):
        return self.db.authenticate_user(username, password)

    def verify_admin_password(self, password):
        return self.db.verify_admin_password(password)

    def get_reference_options(self):
        return self.db.list_references()

    def get_base_color_options(self):
        return self.db.list_base_colors()

    def get_finish_options(self, base_color):
        return self.db.list_finish_options(base_color)

    def compose_variant_label(self, reference, base_color, finish=''):
        return self.db.compose_variant_label(reference, base_color, finish)

    def get_variant_snapshot(self, reference, base_color, finish=''):
        return self.db.get_variant_snapshot(reference, base_color, finish)

    def get_stock_overview(self, reference='', base_color='', finish=''):
        return self.db.list_stock_overview(reference, base_color, finish)

    def get_dashboard_metrics(self):
        return self.db.get_dashboard_metrics()

    def get_movement_timeline(self, days=7):
        return self.db.get_movement_timeline(days=days)

    def get_stock_size_distribution(self, reference='', base_color='', finish=''):
        return self.db.get_stock_size_distribution(reference, base_color, finish)

    def get_stock_alerts(self, limit=18):
        return self.db.list_critical_stock_alerts(limit=limit)

    def register_production(self, reference, base_color, finish, size_quantities, created_by='', is_full_sheet=False):
        return self.db.apply_production_entry(
            reference,
            base_color,
            finish,
            size_quantities,
            created_by=created_by,
            is_full_sheet=bool(is_full_sheet),
        )

    def reverse_production_entry(self, movement_id, reversed_by='', extra_note=''):
        return self.db.reverse_production_movement(movement_id, reversed_by=reversed_by, extra_note=extra_note)

    def get_full_sheet_defaults(self):
        return dict(FULL_SHEET_DEFAULT)

    def list_recent_production(self, limit=50, grouped=False, include_hidden=False):
        if grouped:
            return self.db.list_recent_movement_batches('production', limit=limit, include_hidden=include_hidden)
        return self.db.list_recent_movements('production', limit=limit, include_hidden=include_hidden)

    def list_recent_sales(self, limit=50, grouped=False, include_hidden=False):
        if grouped:
            return self.db.list_recent_movement_batches('sale', limit=limit, include_hidden=include_hidden)
        return self.db.list_recent_movements('sale', limit=limit, include_hidden=include_hidden)

    def list_deleted_production_entries(self, limit=100):
        return self.db.list_deleted_production_batches(limit=limit)

    def restore_deleted_production_entry(self, movement_id=None, batch_uid='', restored_by=''):
        return self.db.restore_deleted_production_movement(movement_id=movement_id, batch_uid=batch_uid, restored_by=restored_by)

    def purge_deleted_production_trash(self, movement_id=None, batch_uid='', purged_by='', purge_all=False):
        return self.db.purge_deleted_production_batches(movement_id=movement_id, batch_uid=batch_uid, purged_by=purged_by, purge_all=purge_all)


    def get_report(self, report_type='production', start_date=None, end_date=None):
        rows = self.db.get_report_rows(report_type, start_date, end_date)
        summary = {
            'row_count': len(rows),
            'total_pairs': sum(int(row['quantity']) for row in rows),
            'production_total': sum(int(row['quantity']) for row in rows if row['movement_type'] == 'production'),
            'sales_total': sum(int(row['quantity']) for row in rows if row['movement_type'] == 'sale'),
            'reversal_total': sum(int(row['quantity']) for row in rows if row['movement_type'] == 'reversal'),
        }
        return {'rows': rows, 'summary': summary, 'start_date': start_date or self.db.today_iso(), 'end_date': end_date or start_date or self.db.today_iso(), 'report_type': report_type}

    def get_report_charts(self, report_type='production', start_date=None, end_date=None):
        dataset = self.get_report(report_type, start_date, end_date)
        rows = dataset['rows']
        timeline_map = {}
        reference_totals = {}
        production_totals = {}
        sales_totals = {}
        balance_totals = {}
        for row in rows:
            created_at = str(row.get('created_at') or '').strip()
            movement_date = created_at[:10] if created_at else dataset['start_date']
            bucket = timeline_map.setdefault(movement_date, {'production': 0, 'sales': 0, 'reversal': 0})
            movement_type = row.get('movement_type')
            qty = int(row.get('quantity') or 0)
            reference = str(row.get('reference') or 'Sem ref.').strip() or 'Sem ref.'
            if movement_type == 'sale':
                bucket['sales'] += qty
                sales_totals[reference] = sales_totals.get(reference, 0) + qty
                balance_totals[reference] = balance_totals.get(reference, 0) - qty
            elif movement_type == 'reversal':
                bucket['reversal'] += qty
                balance_totals[reference] = balance_totals.get(reference, 0) + qty
            else:
                bucket['production'] += qty
                production_totals[reference] = production_totals.get(reference, 0) + qty
                balance_totals[reference] = balance_totals.get(reference, 0) + qty
            reference_totals[reference] = reference_totals.get(reference, 0) + qty

        timeline_points = []
        ordered_days = sorted(timeline_map.keys())[-10:]
        for movement_date in ordered_days:
            label = movement_date
            try:
                label = datetime.strptime(movement_date, '%Y-%m-%d').strftime('%d/%m')
            except Exception:
                pass
            timeline_points.append(
                {
                    'label': label,
                    'production': int(timeline_map[movement_date]['production']),
                    'sales': int(timeline_map[movement_date]['sales']),
                    'reversal': int(timeline_map[movement_date]['reversal']),
                }
            )

        top_reference_points = [
            {'label': reference, 'value': int(total)}
            for reference, total in sorted(reference_totals.items(), key=lambda item: (-item[1], item[0]))[:6]
        ]
        top_production_points = [
            {'label': reference, 'value': int(total)}
            for reference, total in sorted(production_totals.items(), key=lambda item: (-item[1], item[0]))[:6]
        ]
        top_sales_points = [
            {'label': reference, 'value': int(total)}
            for reference, total in sorted(sales_totals.items(), key=lambda item: (-item[1], item[0]))[:6]
        ]
        balance_points = [
            {'label': reference, 'value': int(total)}
            for reference, total in sorted(balance_totals.items(), key=lambda item: (-abs(item[1]), item[0]))[:6]
        ]
        return {
            'dataset': dataset,
            'timeline_points': timeline_points,
            'top_reference_points': top_reference_points,
            'top_production_points': top_production_points,
            'top_sales_points': top_sales_points,
            'balance_points': balance_points,
        }


    def _group_report_rows_for_pdf(self, rows):
        grouped = {}
        for row in rows:
            batch_key = str(row.get('batch_uid') or f"movement_{row.get('id')}").strip()
            grouped.setdefault(batch_key, []).append(row)
        batches = []
        for batch_key, members in grouped.items():
            members = sorted(members, key=lambda item: (str(item.get('size') or ''), int(item.get('id') or 0)))
            first = members[0]
            total_pairs = sum(int(item.get('quantity') or 0) for item in members)
            raw_quantity_label = str(first.get('display_quantity_label') or '').strip()
            is_sheet_entry = str(first.get('entry_kind') or '').strip().lower() == 'sheet' or raw_quantity_label.upper() == 'FICHA'
            launch_label = 'FICHA' if is_sheet_entry else (raw_quantity_label or str(total_pairs))
            grade_table = ' | '.join(f"{item.get('size', '-')}: {int(item.get('quantity') or 0)}" for item in members)
            created_at = str(first.get('created_at') or '')
            created_date = created_at[:10] if created_at else ''
            created_time = created_at[11:16] if len(created_at) >= 16 else ''
            base_color = str(first.get('base_color') or '')
            finish = str(first.get('finish') or '')
            batches.append(
                {
                    'batch_uid': batch_key,
                    'created_date': created_date,
                    'created_time': created_time,
                    'reference': str(first.get('reference') or '-'),
                    'material': self._finish_name(base_color, finish),
                    'launch_label': launch_label,
                    'total_label': f"{total_pairs} {'par' if total_pairs == 1 else 'pares'}",
                    'total_pairs': total_pairs,
                    'grade': grade_table or '-',
                    'origin': self._human_origin(first.get('origin')),
                    'movement_type': str(first.get('movement_type') or ''),
                    'sale_number': str(first.get('external_sale_number') or '-'),
                    'created_by': str(first.get('created_by') or '-'),
                }
            )
        batches.sort(key=lambda item: (item['created_date'], item['created_time'], item['reference']), reverse=True)
        return batches


    def build_report_pdf(self, report_type='production', start_date=None, end_date=None, destination_dir=None):
        if SimpleDocTemplate is None:
            raise RuntimeError('A dependência reportlab não está instalada. Instale com: python3 -m pip install reportlab')

        dataset = self.get_report(report_type, start_date, end_date)
        rows = dataset['rows']
        start = dataset['start_date']
        end = dataset['end_date']
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        destination = Path(destination_dir or EXPORT_DIR)
        destination.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"relatorio_{report_type}_{start}_{end}_{stamp}.pdf".replace(':', '-')
        file_path = destination / filename

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            'VertixTitle',
            parent=styles['Heading1'],
            fontName='Helvetica-Bold',
            fontSize=18,
            leading=22,
            textColor=colors.HexColor('#141414'),
            alignment=TA_LEFT,
            spaceAfter=4,
        )
        subtitle_style = ParagraphStyle(
            'MichelleSubtitle',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=11,
            leading=14,
            textColor=colors.HexColor('#82334f'),
            spaceAfter=8,
        )
        meta_style = ParagraphStyle(
            'Meta',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=9,
            leading=12,
            textColor=colors.HexColor('#5b6472'),
        )
        section_style = ParagraphStyle(
            'Section',
            parent=styles['Heading2'],
            fontName='Helvetica-Bold',
            fontSize=12,
            leading=16,
            textColor=colors.HexColor('#0f3d3e'),
            spaceBefore=8,
            spaceAfter=8,
        )
        right_meta = ParagraphStyle(
            'RightMeta',
            parent=meta_style,
            alignment=TA_RIGHT,
        )
        date_header_style = ParagraphStyle(
            'DateHeader',
            parent=styles['Heading3'],
            fontName='Helvetica-Bold',
            fontSize=12,
            leading=16,
            textColor=colors.HexColor('#15262f'),
            spaceBefore=10,
            spaceAfter=6,
        )
        cell_style = ParagraphStyle(
            'Cell',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=8.2,
            leading=10,
            textColor=colors.HexColor('#17222b'),
        )
        cell_bold_style = ParagraphStyle(
            'CellBold',
            parent=cell_style,
            fontName='Helvetica-Bold',
        )
        muted_cell_style = ParagraphStyle(
            'MutedCell',
            parent=cell_style,
            textColor=colors.HexColor('#5b6472'),
        )

        report_names = {
            'production': 'Relatório de Produção',
            'sales': 'Relatório de Saídas / UpSeller',
            'all': 'Relatório Geral de Movimentações',
        }
        pretty_title = report_names.get(report_type, 'Relatório')
        emitted_at = datetime.now().strftime('%d/%m/%Y %H:%M:%S')

        story = []
        story.append(Paragraph('VERTIX INTELIGENCE', title_style))
        story.append(Paragraph('Michelle Calçados', subtitle_style))

        header_table = Table(
            [
                [
                    Paragraph(f'<b>{pretty_title}</b>', section_style),
                    Paragraph(f'<b>Emitido em:</b> {emitted_at}', right_meta),
                ],
                [
                    Paragraph(f'<b>Período:</b> {self._format_period_label(start, end)}', meta_style),
                    Paragraph(f'<b>Registros:</b> {len(rows)}', right_meta),
                ],
                [
                    Paragraph(f'<b>Pares movimentados:</b> {dataset["summary"]["total_pairs"]}', meta_style),
                    Paragraph(f'<b>Tipo:</b> {pretty_title}', right_meta),
                ],
            ],
            colWidths=[115 * mm, 70 * mm],
        )
        header_table.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f7fafb')),
                    ('BOX', (0, 0), (-1, -1), 0.7, colors.HexColor('#d8e3e6')),
                    ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#e6edf0')),
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 12),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 12),
                    ('TOPPADDING', (0, 0), (-1, -1), 8),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.append(header_table)
        story.append(Spacer(1, 5 * mm))

        chart_payload = self.get_report_charts(report_type, start, end)
        executive_summary = Table(
            [
                [
                    Paragraph('<b>Painel executivo</b><br/>Movimentações totais', cell_style),
                    Paragraph('<b>Produção</b><br/>{}'.format(dataset['summary']['production_total']), cell_bold_style),
                    Paragraph('<b>Saídas</b><br/>{}'.format(dataset['summary']['sales_total']), cell_bold_style),
                    Paragraph('<b>Estornos</b><br/>{}'.format(dataset['summary']['reversal_total']), cell_bold_style),
                ]
            ],
            colWidths=[72 * mm, 32 * mm, 32 * mm, 32 * mm],
        )
        executive_summary.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f8fbfc')),
                    ('BOX', (0, 0), (-1, -1), 0.7, colors.HexColor('#d8e3e6')),
                    ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#e6edf0')),
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 10),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 10),
                    ('TOPPADDING', (0, 0), (-1, -1), 8),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.append(executive_summary)
        story.append(Spacer(1, 6 * mm))

        if chart_payload.get('top_production_points') or chart_payload.get('top_sales_points'):
            story.append(Paragraph('Leitura executiva por referência', section_style))
            top_prod_lines = ['<b>Mais produzidas</b>']
            for item in chart_payload.get('top_production_points', [])[:5]:
                top_prod_lines.append(f"• {item['label']}: {item['value']} pares")
            if len(top_prod_lines) == 1:
                top_prod_lines.append('• Sem produção no período.')
            top_sales_lines = ['<b>Mais vendidas</b>']
            for item in chart_payload.get('top_sales_points', [])[:5]:
                top_sales_lines.append(f"• {item['label']}: {item['value']} pares")
            if len(top_sales_lines) == 1:
                top_sales_lines.append('• Sem saídas no período.')
            executive_lists = Table(
                [[Paragraph('<br/>'.join(top_prod_lines), cell_style), Paragraph('<br/>'.join(top_sales_lines), cell_style)]],
                colWidths=[85 * mm, 85 * mm],
            )
            executive_lists.setStyle(
                TableStyle(
                    [
                        ('BACKGROUND', (0, 0), (-1, -1), colors.white),
                        ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#d8e3e6')),
                        ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#eef2f4')),
                        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                        ('LEFTPADDING', (0, 0), (-1, -1), 10),
                        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
                        ('TOPPADDING', (0, 0), (-1, -1), 8),
                        ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                    ]
                )
            )
            story.append(executive_lists)
            story.append(Spacer(1, 6 * mm))

        if not rows:
            story.append(Paragraph('Nenhuma movimentação encontrada para o período selecionado.', meta_style))
        elif report_type == 'production':
            grouped_batches = self._group_report_rows_for_pdf(rows)
            date_map = {}
            for batch in grouped_batches:
                date_map.setdefault(batch['created_date'] or start, []).append(batch)
            for movement_date in sorted(date_map.keys(), reverse=True):
                pretty_date = movement_date
                try:
                    pretty_date = datetime.strptime(movement_date, '%Y-%m-%d').strftime('%d/%m/%Y')
                except Exception:
                    pass
                story.append(Paragraph(f'Produções de {pretty_date}', date_header_style))
                data = [[
                    Paragraph('<b>Referência</b>', cell_style),
                    Paragraph('<b>Material</b>', cell_style),
                    Paragraph('<b>Lançamento</b>', cell_style),
                    Paragraph('<b>Hora</b>', cell_style),
                    Paragraph('<b>Grade</b>', cell_style),
                    Paragraph('<b>Total</b>', cell_style),
                ]]
                for batch in date_map[movement_date]:
                    data.append(
                        [
                            Paragraph(str(batch['reference']), cell_bold_style),
                            Paragraph(str(batch['material']), cell_style),
                            Paragraph(str(batch['launch_label']), cell_bold_style),
                            Paragraph(str(batch['created_time'] or '-'), cell_style),
                            Paragraph(str(batch['grade']), muted_cell_style),
                            Paragraph(str(batch['total_label']), cell_bold_style),
                        ]
                    )
                table = Table(
                    data,
                    repeatRows=1,
                    colWidths=[24 * mm, 38 * mm, 24 * mm, 16 * mm, 68 * mm, 24 * mm],
                )
                table.setStyle(
                    TableStyle(
                        [
                            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f3d3e')),
                            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fbfc')]),
                            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#d7e1e4')),
                            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                            ('LEFTPADDING', (0, 0), (-1, -1), 5),
                            ('RIGHTPADDING', (0, 0), (-1, -1), 5),
                            ('TOPPADDING', (0, 0), (-1, -1), 5),
                            ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
                        ]
                    )
                )
                story.append(table)
                story.append(Spacer(1, 5 * mm))
        else:
            data = [[
                'Data', 'Hora', 'Referência', 'Cor', 'Acabamento', 'Num.', 'Qtd', 'Origem', 'Venda', 'Usuário'
            ]]
            for row in rows:
                date_part, time_part = self._split_dt(row['created_at'])
                data.append(
                    [
                        date_part,
                        time_part,
                        row['reference'],
                        row['base_color'],
                        self._finish_name(row['base_color'], row['finish']),
                        row['size'],
                        str(row['quantity']),
                        self._human_origin(row['origin']),
                        row['external_sale_number'] or '-',
                        row['created_by'] or '-',
                    ]
                )
            table = Table(
                data,
                repeatRows=1,
                colWidths=[18 * mm, 18 * mm, 27 * mm, 20 * mm, 28 * mm, 12 * mm, 12 * mm, 28 * mm, 23 * mm, 22 * mm],
            )
            table.setStyle(
                TableStyle(
                    [
                        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f3d3e')),
                        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                        ('FONTSIZE', (0, 0), (-1, 0), 8.2),
                        ('FONTSIZE', (0, 1), (-1, -1), 7.6),
                        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f8fbfc')]),
                        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#d7e1e4')),
                        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                        ('ALIGN', (5, 1), (6, -1), 'CENTER'),
                        ('LEFTPADDING', (0, 0), (-1, -1), 5),
                        ('RIGHTPADDING', (0, 0), (-1, -1), 5),
                        ('TOPPADDING', (0, 0), (-1, -1), 4),
                        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(table)
            story.append(Spacer(1, 7 * mm))

        footer_data = [
            ['Produção', str(dataset['summary']['production_total'])],
            ['Saídas', str(dataset['summary']['sales_total'])],
            ['Estornos', str(dataset['summary']['reversal_total'])],
            ['Total geral', str(dataset['summary']['total_pairs'])],
        ]
        footer = Table(footer_data, colWidths=[55 * mm, 30 * mm])
        footer.setStyle(
            TableStyle(
                [
                    ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#f7fafb')),
                    ('BOX', (0, 0), (-1, -1), 0.6, colors.HexColor('#d8e3e6')),
                    ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#e6edf0')),
                    ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
                    ('ALIGN', (1, 0), (1, -1), 'RIGHT'),
                    ('LEFTPADDING', (0, 0), (-1, -1), 10),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 10),
                    ('TOPPADDING', (0, 0), (-1, -1), 6),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
                ]
            )
        )
        story.append(footer)

        doc = SimpleDocTemplate(
            str(file_path),
            pagesize=A4,
            leftMargin=14 * mm,
            rightMargin=14 * mm,
            topMargin=14 * mm,
            bottomMargin=14 * mm,
        )
        doc.build(story)
        return str(file_path)

    def _default_internal_tasks(self):
        return [
            {'id': 'task-prioridades', 'title': 'Revisar prioridades de produção', 'priority': 'high', 'done': False},
            {'id': 'task-negativos', 'title': 'Tratar itens zerados e negativos', 'priority': 'high', 'done': False},
            {'id': 'task-integracao', 'title': 'Conferir integração UpSeller', 'priority': 'medium', 'done': False},
            {'id': 'task-ia', 'title': 'Rodar leitura da IA antes do fechamento', 'priority': 'medium', 'done': False},
            {'id': 'task-relatorio', 'title': 'Emitir relatório operacional do dia', 'priority': 'low', 'done': False},
        ]

    def list_internal_tasks(self):
        payload = self.db.get_setting('internal_tasks', None)
        if payload is None:
            payload = self._default_internal_tasks()
            self.db.set_setting('internal_tasks', payload)
        tasks = []
        for index, item in enumerate(payload or []):
            title = str((item or {}).get('title') or '').strip()
            if not title:
                continue
            tasks.append(
                {
                    'id': str((item or {}).get('id') or f'task_{index}_{datetime.now().strftime("%H%M%S")}').strip(),
                    'title': title,
                    'priority': str((item or {}).get('priority') or 'medium').strip().lower() or 'medium',
                    'done': bool((item or {}).get('done', False)),
                }
            )
        if not tasks:
            tasks = self._default_internal_tasks()
            self.db.set_setting('internal_tasks', tasks)
        return tasks

    def _save_internal_tasks(self, tasks):
        normalized = []
        for item in tasks or []:
            title = str((item or {}).get('title') or '').strip()
            if not title:
                continue
            normalized.append(
                {
                    'id': str((item or {}).get('id') or f'task_{len(normalized)+1}_{datetime.now().strftime("%H%M%S")}').strip(),
                    'title': title,
                    'priority': str((item or {}).get('priority') or 'medium').strip().lower() or 'medium',
                    'done': bool((item or {}).get('done', False)),
                }
            )
        self.db.set_setting('internal_tasks', normalized)
        return normalized

    def add_internal_task(self, title, priority='medium'):
        title = str(title or '').strip()
        if not title:
            raise ValueError('Digite um título válido para a tarefa.')
        tasks = self.list_internal_tasks()
        task_id = f"task_{datetime.now().strftime('%Y%m%d%H%M%S%f')}"
        tasks.insert(0, {'id': task_id, 'title': title, 'priority': str(priority or 'medium').strip().lower() or 'medium', 'done': False})
        return self._save_internal_tasks(tasks)

    def toggle_internal_task(self, task_id, done=None):
        task_id = str(task_id or '').strip()
        tasks = self.list_internal_tasks()
        for item in tasks:
            if item['id'] != task_id:
                continue
            item['done'] = (not item['done']) if done is None else bool(done)
            break
        return self._save_internal_tasks(tasks)

    def delete_internal_task(self, task_id):
        task_id = str(task_id or '').strip()
        tasks = [item for item in self.list_internal_tasks() if item['id'] != task_id]
        return self._save_internal_tasks(tasks)

    def _top_reference_totals(self, movement_type='production', days=7, limit=6):
        days = max(1, int(days or 7))
        end_date = self.db.today_iso()
        start_date = (datetime.now() - timedelta(days=days - 1)).strftime('%Y-%m-%d')
        report_key = 'production' if movement_type == 'production' else 'sales'
        rows = self.db.get_report_rows(report_key, start_date, end_date)
        aggregated = defaultdict(int)
        for row in rows:
            aggregated[str(row.get('reference') or 'Sem ref.').strip() or 'Sem ref.'] += int(row.get('quantity') or 0)
        return [
            {'label': reference, 'value': int(total)}
            for reference, total in sorted(aggregated.items(), key=lambda item: (-item[1], item[0]))[: max(1, int(limit or 6))]
        ]

    def _build_reference_pressure(self, days=7, limit=6):
        days = max(1, int(days or 7))
        end_date = self.db.today_iso()
        start_date = (datetime.now() - timedelta(days=days - 1)).strftime('%Y-%m-%d')
        overview_rows = self.db.list_stock_overview()
        movement_rows = self.db.get_report_rows('all', start_date, end_date)
        movement_map = defaultdict(lambda: {'production': 0, 'sales': 0, 'reversal': 0})
        for row in movement_rows:
            key = (
                str(row.get('reference') or '').strip().upper(),
                str(row.get('base_color') or '').strip(),
                str(row.get('finish') or '').strip(),
            )
            movement_type = str(row.get('movement_type') or '').strip()
            if movement_type == 'sale':
                movement_map[key]['sales'] += int(row.get('quantity') or 0)
            elif movement_type == 'reversal':
                movement_map[key]['reversal'] += int(row.get('quantity') or 0)
            else:
                movement_map[key]['production'] += int(row.get('quantity') or 0)

        items = []
        for row in overview_rows:
            key = (
                str(row.get('reference') or '').strip().upper(),
                str(row.get('base_color') or '').strip(),
                str(row.get('finish') or '').strip(),
            )
            movement = movement_map.get(key, {'production': 0, 'sales': 0, 'reversal': 0})
            production_recent = int(movement.get('production', 0) or 0)
            sales_recent = max(0, int(movement.get('sales', 0) or 0) - int(movement.get('reversal', 0) or 0))
            stock_total = int(row.get('total_pairs', 0) or 0)
            daily_sales = (sales_recent / float(days)) if sales_recent > 0 else 0.0
            coverage_days = (stock_total / daily_sales) if daily_sales > 0 else None
            if stock_total <= 0:
                priority = 'Alta'
                risk_score = 100 + abs(stock_total)
            elif coverage_days is not None and coverage_days <= 2:
                priority = 'Alta'
                risk_score = 90 - coverage_days
            elif coverage_days is not None and coverage_days <= 5:
                priority = 'Média'
                risk_score = 70 - coverage_days
            elif sales_recent > production_recent and stock_total <= sales_recent:
                priority = 'Média'
                risk_score = 62 + (sales_recent - production_recent)
            else:
                priority = 'Baixa'
                risk_score = max(18, sales_recent - production_recent)
            items.append(
                {
                    'reference': row.get('reference', ''),
                    'base_color': row.get('base_color', ''),
                    'finish': row.get('finish', ''),
                    'variant_label': row.get('variant_label') or self.compose_variant_label(row.get('reference', ''), row.get('base_color', ''), row.get('finish', '')),
                    'stock_total': stock_total,
                    'production_recent': production_recent,
                    'sales_recent': sales_recent,
                    'coverage_days': None if coverage_days is None else round(coverage_days, 1),
                    'priority': priority,
                    'risk_score': round(float(risk_score), 1),
                    'summary': (
                        f"Saldo {stock_total} | produção {production_recent} | saída {sales_recent}"
                        if coverage_days is None
                        else f"Saldo {stock_total} | cobertura estimada {round(coverage_days, 1)} dia(s)"
                    ),
                }
            )
        items.sort(key=lambda item: (-item['risk_score'], item['variant_label']))
        return items[: max(1, int(limit or 6))]

    def get_alert_center(self, limit=10):
        items = []
        for alert in self.db.list_open_operational_alerts(limit=max(6, int(limit or 10))):
            items.append(
                {
                    'severity': str(alert.get('severity') or 'medium').strip().lower(),
                    'title': alert.get('variant_label') or 'Sistema',
                    'message': str(alert.get('message') or '').strip(),
                    'source': 'IA',
                }
            )
        for alert in self.db.list_critical_stock_alerts(limit=max(6, int(limit or 10))):
            severity = 'critical' if str(alert.get('severity') or '') == 'negative' else 'high'
            material = alert.get('finish_display') or alert.get('color_display') or alert.get('variant_label') or 'Item'
            items.append(
                {
                    'severity': severity,
                    'title': f"{alert.get('reference', '-') } • {material}",
                    'message': f"Numeração {alert.get('size', '-')} com saldo {alert.get('quantity', 0)}.",
                    'source': 'Estoque',
                }
            )
        integration = self.get_connection_summary()
        if str(integration.get('last_state') or '').strip().lower() not in {'success', 'live'}:
            items.append(
                {
                    'severity': 'high',
                    'title': 'Integração UpSeller',
                    'message': str(integration.get('message') or 'A integração precisa de atenção.').strip(),
                    'source': 'Integração',
                }
            )
        runtime = self.get_ai_runtime_status()
        if str(runtime.get('mode') or '').strip().lower() not in {'openai_live', 'local_fallback', 'local_enhanced'}:
            items.append(
                {
                    'severity': 'medium',
                    'title': 'iTeligence Michelle',
                    'message': str(runtime.get('details') or 'Verifique a configuração da IA.').strip(),
                    'source': 'IA',
                }
            )
        unique = []
        seen = set()
        severity_order = {'critical': 4, 'high': 3, 'medium': 2, 'low': 1}
        for item in sorted(items, key=lambda row: (-severity_order.get(row['severity'], 0), row['title'], row['message'])):
            fingerprint = (item['title'], item['message'])
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            unique.append(item)
        return unique[: max(1, int(limit or 10))]

    def get_executive_dashboard(self, days=7):
        days = max(5, min(int(days or 7), 30))
        metrics = self.db.get_dashboard_metrics()
        ai_dashboard = self.ai.get_dashboard(limit=8)
        integration = self.get_connection_summary()
        ai_runtime = self.get_ai_runtime_status()
        timeline = self.db.get_movement_timeline(days=days)
        pressure = self._build_reference_pressure(days=days, limit=6)
        tasks = self.list_internal_tasks()
        open_tasks = sum(1 for item in tasks if not item.get('done'))
        return {
            'metrics': metrics,
            'timeline': timeline,
            'top_produced': self._top_reference_totals('production', days=days, limit=6),
            'top_sold': self._top_reference_totals('sale', days=days, limit=6),
            'pressure': pressure,
            'alerts': self.get_alert_center(limit=10),
            'recommendations': ai_dashboard.get('recommendations', []) or [],
            'integration': integration,
            'ai_runtime': ai_runtime,
            'tasks': tasks,
            'summary_cards': {
                'stock_total': {'value': int(metrics.get('stock_total', 0) or 0), 'subtitle': 'saldo atual da operação'},
                'production_today': {'value': int(metrics.get('production_today', 0) or 0), 'subtitle': 'produzidos hoje'},
                'sales_today': {'value': int(metrics.get('sales_today', 0) or 0), 'subtitle': 'saídas registradas hoje'},
                'critical': {'value': int(metrics.get('negative_sizes', 0) or 0) + int(metrics.get('zero_sizes', 0) or 0), 'subtitle': 'numerações críticas'},
                'alerts': {'value': len(self.get_alert_center(limit=10)), 'subtitle': 'alertas operacionais'},
                'tasks_open': {'value': open_tasks, 'subtitle': 'tarefas pendentes'},
            },
        }

    def get_sync_config(self):
        return self.upseller.load_config()

    def save_sync_config(self, config):
        return self.upseller.save_config(config)

    def test_sync_connection(self):
        return self.upseller.test_connection()

    def get_connection_summary(self):
        return self.upseller.build_connection_summary()

    def scan_upseller_now(self, created_by='upseller', force=False):
        return self.upseller.scan_all_sources(created_by=created_by, force=force)

    def get_last_sync_summary(self):
        return self.upseller.get_last_summary()

    def get_integration_status(self):
        return self.db.get_integration_status()

    def list_sync_jobs(self, limit=50):
        return self.upseller.list_sync_logs(limit=limit)

    def list_external_sales(self, limit=50):
        return self.upseller.list_synced_sales(limit=limit)

    def list_integration_logs(self, limit=50):
        return self.upseller.list_integration_logs(limit=limit)

    def open_file_for_print(self, file_path):
        if sys.platform.startswith('darwin'):
            subprocess.Popen(['open', file_path])
            return
        if os.name == 'nt':
            os.startfile(file_path)
            return
        subprocess.Popen(['xdg-open', file_path])

    def allowed_sizes(self):
        return list(ALLOWED_SIZES)

    def color_finish_map(self):
        return dict(COLOR_FINISH_MAP)

    def _finish_name(self, base_color, finish):
        return self.db.get_finish_display(base_color, finish) or '-'

    def _human_origin(self, origin):
        mapping = {
            'production': 'Produção',
            'manual_sale': 'Saída manual',
            'UpSeller': 'UpSeller',
            'upseller': 'UpSeller',
        }
        return mapping.get(origin, origin or '-')

    def _split_dt(self, value):
        value = str(value or '').strip()
        if ' ' in value:
            date_part, time_part = value.split(' ', 1)
            return date_part, time_part[:8]
        return value, ''

    def _format_period_label(self, start_date, end_date):
        if start_date == end_date:
            return self._human_date(start_date)
        return f'{self._human_date(start_date)} até {self._human_date(end_date)}'

    def _human_date(self, iso_date):
        try:
            return datetime.strptime(iso_date, '%Y-%m-%d').strftime('%d/%m/%Y')
        except Exception:
            return str(iso_date)


    def get_ai_dashboard(self, limit=6):
        return self.ai.get_dashboard(limit=limit)

    def run_ai_cycle(self, trigger='manual', send_notifications=True):
        return self.ai.run_cycle(trigger=trigger, send_notifications=send_notifications)

    def get_ai_status(self):
        return self.ai.get_status()

    def get_ai_runtime_status(self):
        return self.ai.get_runtime_status()

    def send_startup_activation(self, reason='app_start', warmup=None):
        return self.ai.send_activation_message(reason=reason, warmup=warmup)

    def test_notification_channels(self):
        return self.ai.send_activation_message(reason='manual_test', warmup=None)

    def ask_michelle(self, question, context=None):
        return self.ai.ask_operational_chat(question, context=context)

    def list_ai_chat_messages(self, limit=50):
        return self.db.list_ai_chat_messages(limit=limit)

    def get_notification_config(self):
        return self.notifier.load_config()

    def get_notification_health(self):
        return self.notifier.get_channel_status()

    def list_notification_dispatches(self, limit=50, channel=None):
        return self.db.list_notification_dispatches(limit=limit, channel=channel)
