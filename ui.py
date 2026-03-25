from __future__ import annotations

import html
import threading
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QDate, QObject, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPainterPath, QPen, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from database import ALLOWED_SIZES
from services import InventoryService

MESES_PT = [
    'janeiro',
    'fevereiro',
    'março',
    'abril',
    'maio',
    'junho',
    'julho',
    'agosto',
    'setembro',
    'outubro',
    'novembro',
    'dezembro',
]

MODULE_META = {
    'stock': {
        'title': 'Estoque',
        'subtitle': 'Consulta operacional, leitura da grade, alertas inteligentes e prioridades em tempo real.',
    },
    'production': {
        'title': 'Setor de Produção',
        'subtitle': 'Lançamento de produção, ficha completa, histórico recente e conferência operacional do setor.',
    },
    'integration': {
        'title': 'UpSeller / Saída',
        'subtitle': 'Conexão, sincronização, importações, saídas registradas e auditoria da integração.',
    },
}

PRIORITY_LABELS = {
    'critical': 'Crítico',
    'high': 'Alta',
    'medium': 'Média',
    'low': 'Baixa',
    'positive': 'Positivo',
    'ok': 'OK',
}

MOVEMENT_LABELS = {
    'production': 'Produção',
    'sale': 'Saída',
    'reversal': 'Estorno',
}


# ---------------------------
# Helpers
# ---------------------------

def safe_int(value: Any) -> int:
    try:
        return int(value or 0)
    except Exception:
        return 0


def human_number(value: Any) -> str:
    return f"{safe_int(value):,}".replace(',', '.')


def format_date_pt(value: str | date | None = None) -> str:
    value = value or date.today()
    if isinstance(value, str):
        try:
            value = datetime.strptime(value, '%Y-%m-%d').date()
        except Exception:
            return str(value)
    weekday = [
        'segunda-feira',
        'terça-feira',
        'quarta-feira',
        'quinta-feira',
        'sexta-feira',
        'sábado',
        'domingo',
    ][value.weekday()]
    return f'{weekday}, {value.day:02d} de {MESES_PT[value.month - 1]} de {value.year}'


def format_date_header(value: datetime | date | None = None) -> str:
    current = value or datetime.now()
    if isinstance(current, datetime):
        current = current.date()
    weekday = [
        'segunda-feira',
        'terça-feira',
        'quarta-feira',
        'quinta-feira',
        'sexta-feira',
        'sábado',
        'domingo',
    ][current.weekday()]
    return f'{weekday}, {current.day:02d} de {MESES_PT[current.month - 1]} de {current.year}'


def format_datetime_short(value: str) -> str:
    raw = str(value or '').strip()
    if not raw:
        return '-'
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(raw[:19], fmt).strftime('%d/%m/%Y %H:%M')
        except Exception:
            pass
    if ' ' in raw:
        date_part, time_part = raw.split(' ', 1)
        try:
            return datetime.strptime(date_part, '%Y-%m-%d').strftime('%d/%m/%Y') + f' {time_part[:5]}'
        except Exception:
            return raw
    return raw


def clear_layout(layout: QVBoxLayout | QHBoxLayout | QGridLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        child_layout = item.layout()
        if widget is not None:
            widget.deleteLater()
        elif child_layout is not None:
            clear_layout(child_layout)


def set_table_item(table: QTableWidget, row: int, column: int, value: Any, *, align: Qt.AlignmentFlag = Qt.AlignLeft | Qt.AlignVCenter) -> None:
    item = QTableWidgetItem(str(value if value is not None else ''))
    item.setTextAlignment(int(align))
    table.setItem(row, column, item)


# ---------------------------
# Background worker bridge
# ---------------------------

class WorkerBridge(QObject):
    finished = Signal(object)
    failed = Signal(str)


# ---------------------------
# Small modern widgets
# ---------------------------

class EmptyStateWidget(QFrame):
    def __init__(self, title: str, subtitle: str = '', compact: bool = False, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('emptyCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(6)
        title_label = QLabel(title)
        title_label.setObjectName('emptyTitle')
        subtitle_label = QLabel(subtitle)
        subtitle_label.setObjectName('emptySubtitle')
        subtitle_label.setWordWrap(True)
        if compact:
            layout.setContentsMargins(14, 12, 14, 12)
        layout.addWidget(title_label)
        if subtitle:
            layout.addWidget(subtitle_label)


class MetricCard(QFrame):
    def __init__(self, title: str, value: str = '0', subtitle: str = '', tone: str = 'default', parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('metricCard')
        self.setProperty('tone', tone)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(6)
        self.title_label = QLabel(title)
        self.title_label.setObjectName('metricTitle')
        self.value_label = QLabel(value)
        self.value_label.setObjectName('metricValue')
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName('metricSubtitle')
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        layout.addWidget(self.subtitle_label)

    def set_data(self, value: Any, subtitle: str | None = None, tone: str | None = None) -> None:
        self.value_label.setText(str(value))
        if subtitle is not None:
            self.subtitle_label.setText(str(subtitle))
        if tone is not None:
            self.setProperty('tone', tone)
            self.style().unpolish(self)
            self.style().polish(self)


class InfoPill(QLabel):
    def __init__(self, text: str = '', severity: str = 'medium', parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setObjectName('pill')
        self.setProperty('severity', severity)
        self.setAlignment(Qt.AlignCenter)

    def set_data(self, text: str, severity: str = 'medium') -> None:
        self.setText(text)
        self.setProperty('severity', severity)
        self.style().unpolish(self)
        self.style().polish(self)


class SectionCard(QFrame):
    def __init__(self, title: str, subtitle: str = '', parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('sectionCard')
        self.outer_layout = QVBoxLayout(self)
        self.outer_layout.setContentsMargins(20, 18, 20, 18)
        self.outer_layout.setSpacing(14)
        header = QVBoxLayout()
        header.setSpacing(4)
        self.title_label = QLabel(title)
        self.title_label.setObjectName('sectionTitle')
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName('sectionSubtitle')
        self.subtitle_label.setWordWrap(True)
        header.addWidget(self.title_label)
        if subtitle:
            header.addWidget(self.subtitle_label)
        self.outer_layout.addLayout(header)
        self.body_layout = QVBoxLayout()
        self.body_layout.setSpacing(12)
        self.outer_layout.addLayout(self.body_layout)


class GradientHeaderCard(QFrame):
    def __init__(self, eyebrow: str, title: str, subtitle: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('heroCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(6)
        self.eyebrow_label = QLabel(eyebrow)
        self.eyebrow_label.setObjectName('heroEyebrow')
        self.title_label = QLabel(title)
        self.title_label.setObjectName('heroTitle')
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName('heroSubtitle')
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.eyebrow_label)
        layout.addWidget(self.title_label)
        layout.addWidget(self.subtitle_label)

    def set_data(self, eyebrow: str, title: str, subtitle: str) -> None:
        self.eyebrow_label.setText(eyebrow)
        self.title_label.setText(title)
        self.subtitle_label.setText(subtitle)


class SnapshotCard(QFrame):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('snapshotCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(14)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(4)
        self.title_label = QLabel('Saldo atual do item')
        self.title_label.setObjectName('sectionTitle')
        self.subtitle_label = QLabel('Selecione uma combinação para visualizar a grade completa e o comportamento do item.')
        self.subtitle_label.setObjectName('sectionSubtitle')
        self.subtitle_label.setWordWrap(True)
        self.total_label = QLabel('0 pares')
        self.total_label.setObjectName('heroValue')
        self.day_label = QLabel('Produção hoje: 0 • Saídas hoje: 0 • Estornos hoje: 0')
        self.day_label.setObjectName('metricSubtitle')
        left.addWidget(self.title_label)
        left.addWidget(self.subtitle_label)
        left.addWidget(self.total_label)
        left.addWidget(self.day_label)
        top_row.addLayout(left, 1)

        right = QVBoxLayout()
        right.setSpacing(8)
        right.setAlignment(Qt.AlignTop)
        self.status_pill = InfoPill('Leitura pronta', 'positive')
        self.variant_label = QLabel('Nenhum item selecionado')
        self.variant_label.setObjectName('inlineLabel')
        self.variant_label.setWordWrap(True)
        right.addWidget(self.status_pill, 0, Qt.AlignRight)
        right.addWidget(self.variant_label, 0, Qt.AlignRight)
        top_row.addLayout(right)
        layout.addLayout(top_row)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(10)
        self.size_labels: Dict[str, QLabel] = {}
        self.size_cards: Dict[str, QFrame] = {}
        for index, size in enumerate(ALLOWED_SIZES):
            card = QFrame()
            card.setObjectName('sizeMiniCard')
            size_layout = QVBoxLayout(card)
            size_layout.setContentsMargins(12, 10, 12, 10)
            size_layout.setSpacing(2)
            label_size = QLabel(size)
            label_size.setObjectName('sizeMiniTitle')
            label_value = QLabel('0')
            label_value.setObjectName('sizeMiniValue')
            label_pairs = QLabel('pares')
            label_pairs.setObjectName('sizeMiniPairs')
            size_layout.addWidget(label_size)
            size_layout.addWidget(label_value)
            size_layout.addWidget(label_pairs)
            grid.addWidget(card, 0, index)
            self.size_labels[size] = label_value
            self.size_cards[size] = card
        layout.addLayout(grid)

    def update_snapshot(self, snapshot: Dict[str, Any]) -> None:
        matrix = snapshot.get('matrix', {}) if isinstance(snapshot, dict) else {}
        total_pairs = safe_int(snapshot.get('total_pairs'))
        produced_today = safe_int(snapshot.get('produced_today'))
        sold_today = safe_int(snapshot.get('sold_today'))
        reversed_today = safe_int(snapshot.get('reversed_today'))
        negative_sizes = set(snapshot.get('negative_sizes') or [])
        self.variant_label.setText(snapshot.get('variant_label') or 'Nenhum item selecionado')
        self.total_label.setText(f'{human_number(total_pairs)} pares')
        self.day_label.setText(
            f'Produção hoje: {human_number(produced_today)} • Saídas hoje: {human_number(sold_today)} • Estornos hoje: {human_number(reversed_today)}'
        )
        severity = 'positive'
        if negative_sizes:
            severity = 'critical'
            self.status_pill.set_data('Há numerações negativas', severity)
        elif total_pairs <= 0:
            severity = 'high'
            self.status_pill.set_data('Estoque zerado', severity)
        else:
            self.status_pill.set_data('Item pronto para leitura', severity)
        for size in ALLOWED_SIZES:
            value = safe_int(matrix.get(size))
            self.size_labels[size].setText(str(value))
            tone = 'positive'
            if value < 0:
                tone = 'critical'
            elif value == 0:
                tone = 'high'
            self.size_cards[size].setProperty('tone', tone)
            self.size_cards[size].style().unpolish(self.size_cards[size])
            self.size_cards[size].style().polish(self.size_cards[size])


class ModernTable(QTableWidget):
    def __init__(self, columns: List[str], parent: QWidget | None = None):
        super().__init__(0, len(columns), parent)
        self._columns = list(columns)
        self.setHorizontalHeaderLabels(columns)
        self.setAlternatingRowColors(True)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setWordWrap(False)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setShowGrid(False)
        self.setSortingEnabled(False)
        self.setObjectName('dataTable')
        header = self.horizontalHeader()
        for idx in range(len(columns)):
            header.setSectionResizeMode(idx, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(len(columns) - 1, QHeaderView.Stretch)

    def fill_rows(self, rows: List[List[Any]]) -> None:
        self.setRowCount(len(rows))
        for row_index, values in enumerate(rows):
            for column_index, value in enumerate(values):
                align = Qt.AlignLeft | Qt.AlignVCenter
                if isinstance(value, (int, float)):
                    align = Qt.AlignCenter
                set_table_item(self, row_index, column_index, value, align=align)
        self.resizeRowsToContents()


class BaseChart(QWidget):
    def __init__(self, minimum_height: int = 240, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMinimumHeight(minimum_height)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def _draw_empty(self, painter: QPainter, rect: QRectF, title: str = 'Sem dados suficientes') -> None:
        painter.save()
        painter.setPen(QColor('#7f93a8'))
        painter.drawText(rect, Qt.AlignCenter, title)
        painter.restore()


class MultiSeriesLineChart(BaseChart):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(250, parent)
        self.points: List[Dict[str, Any]] = []
        self.series = [
            ('production', 'Produção', QColor('#4c8cff')),
            ('sales', 'Saída', QColor('#27c39f')),
            ('reversal', 'Estorno', QColor('#f59e0b')),
        ]

    def set_points(self, points: List[Dict[str, Any]]) -> None:
        self.points = list(points or [])
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        painter.fillRect(rect, QColor('#09111b'))
        painter.setPen(QPen(QColor('#1a2c3f'), 1))
        painter.drawRoundedRect(rect, 16, 16)
        if not self.points:
            self._draw_empty(painter, rect)
            return

        chart_rect = rect.adjusted(18, 28, -18, -34)
        max_value = max(
            [1]
            + [
                max(safe_int(item.get(key)) for key, _, _ in self.series)
                for item in self.points
            ]
        )
        if max_value <= 0:
            max_value = 1

        # grid
        painter.setPen(QPen(QColor('#173048'), 1))
        for step in range(5):
            y = chart_rect.top() + (chart_rect.height() / 4) * step
            painter.drawLine(chart_rect.left(), y, chart_rect.right(), y)

        left_pad = 36
        right_pad = 6
        plot_rect = chart_rect.adjusted(left_pad, 0, -right_pad, -20)
        painter.setPen(QColor('#6f859d'))
        for step in range(5):
            value = int(max_value - (max_value / 4) * step)
            y = plot_rect.top() + (plot_rect.height() / 4) * step
            painter.drawText(QRectF(chart_rect.left(), y - 10, left_pad - 6, 20), Qt.AlignRight | Qt.AlignVCenter, str(value))

        count = max(1, len(self.points) - 1)
        for idx, point in enumerate(self.points):
            x = plot_rect.left() + (plot_rect.width() / count) * idx if len(self.points) > 1 else plot_rect.center().x()
            painter.setPen(QColor('#6f859d'))
            painter.drawText(QRectF(x - 30, plot_rect.bottom() + 6, 60, 18), Qt.AlignCenter, str(point.get('label') or ''))

        for key, label, color in self.series:
            values = [safe_int(item.get(key)) for item in self.points]
            if not any(values):
                continue
            path = QPainterPath()
            for idx, value in enumerate(values):
                x = plot_rect.left() + (plot_rect.width() / count) * idx if len(values) > 1 else plot_rect.center().x()
                y = plot_rect.bottom() - (value / max_value) * plot_rect.height()
                if idx == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            painter.setPen(QPen(color, 2.4))
            painter.drawPath(path)
            painter.setBrush(color)
            for idx, value in enumerate(values):
                x = plot_rect.left() + (plot_rect.width() / count) * idx if len(values) > 1 else plot_rect.center().x()
                y = plot_rect.bottom() - (value / max_value) * plot_rect.height()
                painter.drawEllipse(QPointF(x, y), 3.6, 3.6)

        # legend
        legend_x = rect.left() + 18
        legend_y = rect.top() + 10
        offset = 0
        for key, label, color in self.series:
            painter.setBrush(color)
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(QRectF(legend_x + offset, legend_y, 12, 12), 4, 4)
            painter.setPen(QColor('#c9d7e6'))
            painter.drawText(QRectF(legend_x + offset + 18, legend_y - 1, 70, 14), Qt.AlignLeft | Qt.AlignVCenter, label)
            offset += 96


class HorizontalBarChart(BaseChart):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(240, parent)
        self.items: List[Dict[str, Any]] = []

    def set_items(self, items: List[Dict[str, Any]]) -> None:
        self.items = list(items or [])[:8]
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        painter.fillRect(rect, QColor('#09111b'))
        painter.setPen(QPen(QColor('#1a2c3f'), 1))
        painter.drawRoundedRect(rect, 16, 16)
        if not self.items:
            self._draw_empty(painter, rect)
            return

        inner = rect.adjusted(18, 18, -18, -18)
        label_width = 110
        value_width = 52
        bar_rect = inner.adjusted(label_width, 0, -value_width, 0)
        max_value = max([1] + [abs(safe_int(item.get('value'))) for item in self.items])
        row_height = min(34, max(22, int(bar_rect.height() / max(1, len(self.items)))))
        total_height = row_height * len(self.items)
        start_y = inner.top() + max(0, (inner.height() - total_height) / 2)

        for idx, item in enumerate(self.items):
            value = safe_int(item.get('value'))
            label = str(item.get('label') or '-')
            y = start_y + idx * row_height
            track = QRectF(bar_rect.left(), y + 7, bar_rect.width(), 16)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor('#102031'))
            painter.drawRoundedRect(track, 8, 8)
            width = max(6.0, (abs(value) / max_value) * track.width()) if value else 0
            fill = QRectF(track.left(), track.top(), width, track.height())
            tone = QColor('#4c8cff')
            if value < 0:
                tone = QColor('#f97316')
            elif value == 0:
                tone = QColor('#4b5e75')
            elif idx % 2:
                tone = QColor('#27c39f')
            painter.setBrush(tone)
            if width > 0:
                painter.drawRoundedRect(fill, 8, 8)

            painter.setPen(QColor('#dce8f5'))
            painter.drawText(QRectF(inner.left(), y, label_width - 12, row_height), Qt.AlignLeft | Qt.AlignVCenter, label)
            painter.drawText(QRectF(track.right() + 10, y, value_width - 10, row_height), Qt.AlignRight | Qt.AlignVCenter, str(value))


class SizeDistributionChart(BaseChart):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(220, parent)
        self.points: List[Dict[str, Any]] = []
        self.label = ''

    def set_distribution(self, payload: Dict[str, Any]) -> None:
        payload = payload or {}
        self.label = str(payload.get('label') or '')
        self.points = list(payload.get('points') or [])
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(12, 12, -12, -12)
        painter.fillRect(rect, QColor('#09111b'))
        painter.setPen(QPen(QColor('#1a2c3f'), 1))
        painter.drawRoundedRect(rect, 16, 16)
        if not self.points:
            self._draw_empty(painter, rect)
            return

        inner = rect.adjusted(16, 18, -16, -24)
        painter.setPen(QColor('#c8d6e5'))
        painter.drawText(QRectF(inner.left(), inner.top(), inner.width(), 18), Qt.AlignLeft | Qt.AlignVCenter, self.label[:60])
        plot = inner.adjusted(0, 28, 0, -16)
        max_value = max([1] + [abs(safe_int(point.get('quantity'))) for point in self.points])
        slot_width = plot.width() / max(1, len(self.points))
        bar_width = min(40, slot_width * 0.56)
        zero_y = plot.bottom()
        painter.setPen(QPen(QColor('#173048'), 1))
        painter.drawLine(plot.left(), zero_y, plot.right(), zero_y)
        for idx, point in enumerate(self.points):
            quantity = safe_int(point.get('quantity'))
            x = plot.left() + slot_width * idx + (slot_width - bar_width) / 2
            height = (abs(quantity) / max_value) * (plot.height() - 18)
            y = zero_y - height
            tone = QColor('#4c8cff')
            if quantity < 0:
                tone = QColor('#ef4444')
            elif quantity == 0:
                tone = QColor('#465a6d')
            painter.setPen(Qt.NoPen)
            painter.setBrush(tone)
            painter.drawRoundedRect(QRectF(x, y, bar_width, max(4.0, height)), 8, 8)
            painter.setPen(QColor('#dce8f5'))
            painter.drawText(QRectF(x - 8, zero_y + 4, bar_width + 16, 16), Qt.AlignCenter, str(point.get('size') or ''))
            painter.drawText(QRectF(x - 8, y - 18, bar_width + 16, 16), Qt.AlignCenter, str(quantity))


class ListCard(QFrame):
    def __init__(self, title: str, subtitle: str = '', badge: str = '', severity: str = 'medium', parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('listCard')
        self.setProperty('severity', severity)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.title_label = QLabel(title)
        self.title_label.setObjectName('listTitle')
        header.addWidget(self.title_label, 1)
        self.badge = InfoPill(badge, severity)
        self.badge.setVisible(bool(badge))
        header.addWidget(self.badge)
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName('listSubtitle')
        self.subtitle_label.setWordWrap(True)
        layout.addLayout(header)
        if subtitle:
            layout.addWidget(self.subtitle_label)

    def set_severity(self, severity: str) -> None:
        self.setProperty('severity', severity)
        self.style().unpolish(self)
        self.style().polish(self)


class TaskItemCard(QFrame):
    toggled = Signal(str, bool)
    deleted = Signal(str)

    def __init__(self, task: Dict[str, Any], parent: QWidget | None = None):
        super().__init__(parent)
        self.task = dict(task or {})
        self.setObjectName('taskCard')
        self.setProperty('severity', str(self.task.get('priority') or 'medium'))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)
        self.check = QCheckBox()
        self.check.setChecked(bool(self.task.get('done')))
        self.check.stateChanged.connect(self._on_toggled)
        layout.addWidget(self.check)

        center = QVBoxLayout()
        center.setSpacing(2)
        self.title_label = QLabel(str(self.task.get('title') or 'Tarefa'))
        self.title_label.setObjectName('listTitle')
        self.priority_label = QLabel(f"Prioridade {PRIORITY_LABELS.get(str(self.task.get('priority') or 'medium'), 'Média')}")
        self.priority_label.setObjectName('listSubtitle')
        center.addWidget(self.title_label)
        center.addWidget(self.priority_label)
        layout.addLayout(center, 1)

        self.priority_pill = InfoPill(PRIORITY_LABELS.get(str(self.task.get('priority') or 'medium'), 'Média'), str(self.task.get('priority') or 'medium'))
        layout.addWidget(self.priority_pill)
        self.delete_button = QPushButton('Remover')
        self.delete_button.setObjectName('ghostButton')
        self.delete_button.clicked.connect(self._on_delete)
        layout.addWidget(self.delete_button)

    def _on_toggled(self, state: int) -> None:
        done = state == int(Qt.Checked)
        self.toggled.emit(str(self.task.get('id') or ''), done)

    def _on_delete(self) -> None:
        self.deleted.emit(str(self.task.get('id') or ''))


class SelectionOptionCard(QFrame):
    clicked = Signal(str)
    double_clicked = Signal(str)

    def __init__(self, value: str, title: str, subtitle: str = '', parent: QWidget | None = None):
        super().__init__(parent)
        self.value = str(value or '').strip()
        self.setObjectName('selectionOptionCard')
        self.setCursor(Qt.PointingHandCursor)
        self.setProperty('active', False)
        self.setProperty('confirmed', False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(6)
        self.title_label = QLabel(title)
        self.title_label.setObjectName('selectionOptionTitle')
        self.subtitle_label = QLabel(str(subtitle or '').strip())
        self.subtitle_label.setObjectName('selectionOptionSubtitle')
        self.subtitle_label.setWordWrap(True)
        layout.addWidget(self.title_label)
        if self.subtitle_label.text():
            layout.addWidget(self.subtitle_label)
        else:
            self.subtitle_label.setVisible(False)

    def set_state(self, active: bool = False, confirmed: bool = False) -> None:
        self.setProperty('active', bool(active))
        self.setProperty('confirmed', bool(confirmed))
        self.style().unpolish(self)
        self.style().polish(self)

    def mousePressEvent(self, event) -> None:
        self.clicked.emit(self.value)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit(self.value)
        super().mouseDoubleClickEvent(event)


class SelectionSummaryCard(QFrame):
    def __init__(self, label: str, value: str, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName('selectionSummaryCard')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(2)
        self.setProperty('summaryKind', str(label or '').strip().lower())
        value_widget = QLabel(value)
        value_widget.setObjectName('selectionSummaryValue')
        value_widget.setWordWrap(True)
        layout.addWidget(value_widget)


class VariantSelectorWidget(QFrame):
    selection_changed = Signal(dict)

    def __init__(
        self,
        service: InventoryService,
        allow_custom_reference: bool = True,
        compact: bool = False,
        progressive: bool = False,
        title_text: str = 'Seleção operacional do item',
        subtitle_text: str = 'Referência, cor e acabamento organizados em cards rápidos.',
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.service = service
        self.allow_custom_reference = bool(allow_custom_reference)
        self.compact = bool(compact)
        self.progressive = bool(progressive)
        self.title_text = title_text
        self.subtitle_text = subtitle_text
        self._building = False

        self.reference_filter = QLineEdit()
        self.reference_filter.setPlaceholderText('Buscar referência ou digitar nova referência...')
        self.reference_filter.textChanged.connect(self._render_reference_cards)

        self.step_pill = InfoPill('Referência', 'medium')

        self.reference_cards_layout = QGridLayout()
        self.reference_cards_layout.setHorizontalSpacing(10)
        self.reference_cards_layout.setVerticalSpacing(10)
        self.color_cards_layout = QGridLayout()
        self.color_cards_layout.setHorizontalSpacing(10)
        self.color_cards_layout.setVerticalSpacing(10)
        self.finish_cards_layout = QGridLayout()
        self.finish_cards_layout.setHorizontalSpacing(10)
        self.finish_cards_layout.setVerticalSpacing(10)
        self.selected_cards_layout = QVBoxLayout()
        self.selected_cards_layout.setSpacing(8)

        self.reference_section = SectionCard('1. Referência', '')
        self.color_section = SectionCard('2. Cor base', '')
        self.finish_section = SectionCard('3. Acabamento', '')
        self.selected_section = SectionCard('Seleção confirmada', '')

        self.reference_options: List[str] = []
        self.color_options: List[str] = []
        self.current_finish_options: List[Dict[str, str]] = []

        self.selected_reference = ''
        self.selected_color = ''
        self.selected_finish_value = ''
        self.selected_finish_label = ''
        self.finish_confirmed = False

        self.active_reference = ''
        self.active_color = ''
        self.active_finish_value = ''

        self.reference_cards: Dict[str, SelectionOptionCard] = {}
        self.color_cards: Dict[str, SelectionOptionCard] = {}
        self.finish_cards: Dict[str, SelectionOptionCard] = {}

        self.back_button = QPushButton('Voltar etapa')
        self.back_button.setObjectName('ghostButton')
        self.back_button.clicked.connect(self.go_back_step)
        self.clear_button = QPushButton('Limpar')
        self.clear_button.setObjectName('ghostButton')
        self.clear_button.clicked.connect(self.clear)

        self._build()
        self.reload_options()

    def _columns(self) -> int:
        return 1 if self.compact else 3

    def _cards_height(self) -> int:
        return 240 if self.compact else 180

    def _build(self) -> None:
        self.setObjectName('sectionCard')
        layout = QVBoxLayout(self)
        if self.compact and self.progressive:
            layout.setContentsMargins(14, 12, 14, 12)
            layout.setSpacing(10)
        else:
            layout.setContentsMargins(18, 16, 18, 16)
            layout.setSpacing(12)

        if not (self.compact and self.progressive):
            title = QLabel(self.title_text)
            title.setObjectName('sectionTitle')
            subtitle = QLabel(self.subtitle_text)
            subtitle.setObjectName('sectionSubtitle')
            subtitle.setWordWrap(True)
            layout.addWidget(title)
            layout.addWidget(subtitle)
            layout.addWidget(self.step_pill)
        else:
            self.step_pill.setVisible(False)

        self.reference_section.body_layout.addWidget(self.reference_filter)
        self.reference_section.body_layout.addWidget(self._build_cards_area(self.reference_cards_layout))
        self.color_section.body_layout.addWidget(self._build_cards_area(self.color_cards_layout))
        self.finish_section.body_layout.addWidget(self._build_cards_area(self.finish_cards_layout))
        self.selected_section.body_layout.addLayout(self.selected_cards_layout)

        layout.addWidget(self.reference_section)
        layout.addWidget(self.color_section)
        layout.addWidget(self.finish_section)
        if not (self.compact and self.progressive):
            layout.addWidget(self.selected_section)

        footer = QHBoxLayout()
        footer.setSpacing(8 if self.compact and self.progressive else 10)
        footer.addStretch(1)
        footer.addWidget(self.back_button)
        footer.addWidget(self.clear_button)
        layout.addLayout(footer)

    def _build_cards_area(self, grid: QGridLayout) -> QWidget:
        wrapper = QWidget()
        wrapper.setLayout(grid)
        scroller = QScrollArea()
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.NoFrame)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroller.setMinimumHeight(self._cards_height())
        if self.compact:
            scroller.setMaximumHeight(300)
        scroller.setWidget(wrapper)
        return scroller

    def reload_options(self) -> None:
        selection = self.get_selection()
        self.reference_options = [str(item or '').strip().upper() for item in self.service.get_reference_options() if str(item or '').strip()]
        self.color_options = [str(item or '').strip() for item in self.service.get_base_color_options() if str(item or '').strip()]
        self.reference_options = sorted(dict.fromkeys(self.reference_options))
        self.color_options = sorted(dict.fromkeys(self.color_options))
        self.set_selection(selection.get('reference', ''), selection.get('base_color', ''), selection.get('finish', ''), emit=False)
        self._render_reference_cards()
        self._render_color_cards()
        self._render_finish_cards()
        self._render_selected_cards()
        self._emit_change()

    def _resolve_finish_label(self, base_color: str, finish_value: str) -> str:
        finish_value = str(finish_value or '').strip()
        for item in self.service.get_finish_options(base_color) if base_color else []:
            if str(item.get('value') or '').strip() == finish_value:
                return str(item.get('label') or finish_value or '').strip()
        return ''

    def _build_option_card(self, value: str, title: str, subtitle: str, clicked_slot, confirmed_slot) -> SelectionOptionCard:
        card = SelectionOptionCard(value, title, subtitle)
        card.clicked.connect(clicked_slot)
        card.double_clicked.connect(confirmed_slot)
        return card

    def _render_reference_cards(self) -> None:
        clear_layout(self.reference_cards_layout)
        self.reference_cards = {}
        query = self.reference_filter.text().strip().upper()
        options = [item for item in self.reference_options if not query or query in item]
        if self.allow_custom_reference and query and query not in self.reference_options:
            options = [query] + options
        if not options:
            self.reference_cards_layout.addWidget(EmptyStateWidget('Nenhuma referência encontrada', 'Digite outra referência para continuar.', compact=True), 0, 0, 1, self._columns())
            return
        columns = self._columns()
        for index, reference in enumerate(options):
            subtitle = ''
            card = self._build_option_card(reference, reference, subtitle, self._preview_reference, self._confirm_reference)
            card.set_state(active=reference == self.active_reference, confirmed=reference == self.selected_reference)
            self.reference_cards[reference] = card
            self.reference_cards_layout.addWidget(card, index // columns, index % columns)

    def _render_color_cards(self) -> None:
        clear_layout(self.color_cards_layout)
        self.color_cards = {}
        if not self.selected_reference:
            return
        if not self.color_options:
            self.color_cards_layout.addWidget(EmptyStateWidget('Sem cores disponíveis', 'Cadastre as cores base para seguir.', compact=True), 0, 0, 1, self._columns())
            return
        columns = self._columns()
        for index, color in enumerate(self.color_options):
            card = self._build_option_card(color, color, '', self._preview_color, self._confirm_color)
            card.set_state(active=color == self.active_color, confirmed=color == self.selected_color)
            self.color_cards[color] = card
            self.color_cards_layout.addWidget(card, index // columns, index % columns)

    def _render_finish_cards(self) -> None:
        clear_layout(self.finish_cards_layout)
        self.finish_cards = {}
        if not self.current_finish_options:
            return
        columns = self._columns()
        for index, item in enumerate(self.current_finish_options):
            value = str(item.get('value') or '').strip()
            label = str(item.get('label') or value or 'Sem acabamento').strip()
            card = self._build_option_card(value, label, '', self._preview_finish, self._confirm_finish)
            confirmed = self.finish_confirmed and value == self.selected_finish_value and label == self.selected_finish_label
            card.set_state(active=value == self.active_finish_value, confirmed=confirmed)
            self.finish_cards[value] = card
            self.finish_cards_layout.addWidget(card, index // columns, index % columns)

    def _render_selected_cards(self) -> None:
        clear_layout(self.selected_cards_layout)
        if self.compact and self.progressive:
            return
        selection = self.get_selection()
        entries = []
        if selection.get('reference'):
            entries.append(('Referência', selection.get('reference')))
        if selection.get('base_color'):
            entries.append(('Cor base', selection.get('base_color')))
        if selection.get('finish_label'):
            entries.append(('Acabamento', selection.get('finish_label')))
        if not entries:
            self.selected_cards_layout.addWidget(EmptyStateWidget('Nenhum item confirmado', 'Os cards confirmados aparecerão aqui em sequência.', compact=True))
            return
        for label, value in entries:
            self.selected_cards_layout.addWidget(SelectionSummaryCard(label, str(value)))

    def _apply_progressive_visibility(self) -> None:
        has_reference = bool(self.selected_reference)
        has_color = bool(self.selected_color)
        has_finish_options = bool(self.current_finish_options)

        if not self.progressive:
            self.reference_section.setVisible(True)
            self.color_section.setVisible(has_reference)
            self.finish_section.setVisible(has_reference and has_color and has_finish_options)
            self.selected_section.setVisible(has_reference or has_color or self.finish_confirmed)
        else:
            self.reference_section.setVisible(not has_reference)
            self.color_section.setVisible(has_reference and not has_color)
            self.finish_section.setVisible(has_reference and has_color and has_finish_options and not self.finish_confirmed)
            self.selected_section.setVisible(False if self.compact else (has_reference or has_color or self.finish_confirmed))

        back_visible = has_reference or has_color or self.finish_confirmed
        self.back_button.setVisible(back_visible)
        if not self.progressive or not self.compact:
            self.selected_section.setVisible(self.selected_section.isVisible() and back_visible)
        if not back_visible:
            self.back_button.setText('Voltar etapa')
        elif self.finish_confirmed:
            self.back_button.setText('Trocar acabamento')
        elif has_color:
            self.back_button.setText('Trocar cor')
        else:
            self.back_button.setText('Trocar referência')

    def _preview_reference(self, value: str) -> None:
        self.active_reference = str(value or '').strip().upper()
        self._render_reference_cards()
        self.step_pill.set_data('Referência', 'high')

    def _confirm_reference(self, value: str) -> None:
        value = str(value or '').strip().upper()
        if not value:
            return
        changed = value != self.selected_reference
        self.selected_reference = value
        self.active_reference = value
        if changed:
            self.selected_color = ''
            self.selected_finish_value = ''
            self.selected_finish_label = ''
            self.finish_confirmed = False
            self.active_color = ''
            self.active_finish_value = ''
            self.current_finish_options = []
        self._render_reference_cards()
        self._render_color_cards()
        self._render_finish_cards()
        self._render_selected_cards()
        self._emit_change()

    def _preview_color(self, value: str) -> None:
        self.active_color = str(value or '').strip()
        self._render_color_cards()
        self.step_pill.set_data('Cor base', 'high')

    def _confirm_color(self, value: str) -> None:
        value = str(value or '').strip()
        if not value or not self.selected_reference:
            return
        changed = value != self.selected_color
        self.selected_color = value
        self.active_color = value
        if changed:
            self.selected_finish_value = ''
            self.selected_finish_label = ''
            self.finish_confirmed = False
            self.active_finish_value = ''
        self.current_finish_options = list(self.service.get_finish_options(value) or [])
        if len(self.current_finish_options) == 1:
            only = self.current_finish_options[0]
            self.selected_finish_value = str(only.get('value') or '').strip()
            self.selected_finish_label = str(only.get('label') or self.selected_finish_value or '').strip()
            self.finish_confirmed = True
            self.active_finish_value = self.selected_finish_value
        self._render_color_cards()
        self._render_finish_cards()
        self._render_selected_cards()
        self._emit_change()

    def _preview_finish(self, value: str) -> None:
        self.active_finish_value = str(value or '').strip()
        self._render_finish_cards()
        self.step_pill.set_data('Acabamento', 'high')

    def _confirm_finish(self, value: str) -> None:
        if not self.current_finish_options:
            return
        value = str(value or '').strip()
        label = ''
        for item in self.current_finish_options:
            if str(item.get('value') or '').strip() == value:
                label = str(item.get('label') or value or '').strip()
                break
        self.selected_finish_value = value
        self.selected_finish_label = label
        self.finish_confirmed = True
        self.active_finish_value = value
        self._render_finish_cards()
        self._render_selected_cards()
        self._emit_change()

    def go_back_step(self) -> None:
        if self.finish_confirmed:
            self.finish_confirmed = False
            self.selected_finish_value = ''
            self.selected_finish_label = ''
            self.active_finish_value = ''
        elif self.selected_color:
            self.selected_color = ''
            self.active_color = ''
            self.current_finish_options = []
            self.selected_finish_value = ''
            self.selected_finish_label = ''
            self.finish_confirmed = False
            self.active_finish_value = ''
        elif self.selected_reference:
            self.selected_reference = ''
            self.active_reference = ''
            self.reference_filter.clear()
        self._render_reference_cards()
        self._render_color_cards()
        self._render_finish_cards()
        self._render_selected_cards()
        self._emit_change()

    def _emit_change(self) -> None:
        selection = self.get_selection()
        has_finish_stage = bool(self.current_finish_options) and bool(self.selected_color)
        if not selection.get('reference'):
            self.step_pill.set_data('Referência', 'medium')
        elif not selection.get('base_color'):
            self.step_pill.set_data('Cor base', 'high')
        elif has_finish_stage and not self.finish_confirmed:
            self.step_pill.set_data('Acabamento', 'high')
        else:
            self.step_pill.set_data('Seleção pronta', 'positive')
        self._apply_progressive_visibility()
        self.selection_changed.emit(selection)

    def get_selection(self) -> Dict[str, str]:
        finish_value = self.selected_finish_value if self.finish_confirmed else ''
        finish_label = self.selected_finish_label if self.finish_confirmed else ''
        return {
            'reference': str(self.selected_reference or '').strip().upper(),
            'base_color': str(self.selected_color or '').strip(),
            'finish': str(finish_value or '').strip(),
            'finish_label': str(finish_label or '').strip(),
        }

    def set_selection(self, reference: str = '', base_color: str = '', finish: str = '', emit: bool = True) -> None:
        self._building = True
        self.selected_reference = str(reference or '').strip().upper()
        self.active_reference = self.selected_reference
        self.selected_color = str(base_color or '').strip()
        self.active_color = self.selected_color
        self.current_finish_options = list(self.service.get_finish_options(self.selected_color) or []) if self.selected_color else []
        self.selected_finish_value = ''
        self.selected_finish_label = ''
        self.finish_confirmed = False
        self.active_finish_value = ''

        if self.selected_reference:
            self.reference_filter.setText(self.selected_reference)
        else:
            self.reference_filter.clear()

        if self.selected_color and self.current_finish_options:
            finish_value = str(finish or '').strip()
            if finish_value:
                self.selected_finish_value = finish_value
                self.selected_finish_label = self._resolve_finish_label(self.selected_color, finish_value)
                self.finish_confirmed = True
                self.active_finish_value = finish_value
            elif len(self.current_finish_options) == 1:
                only = self.current_finish_options[0]
                self.selected_finish_value = str(only.get('value') or '').strip()
                self.selected_finish_label = str(only.get('label') or self.selected_finish_value or '').strip()
                self.finish_confirmed = True
                self.active_finish_value = self.selected_finish_value

        self._building = False
        self._render_reference_cards()
        self._render_color_cards()
        self._render_finish_cards()
        self._render_selected_cards()
        if emit:
            self._emit_change()
        else:
            self._apply_progressive_visibility()

    def clear(self) -> None:
        self.reference_filter.clear()
        self.selected_reference = ''
        self.selected_color = ''
        self.selected_finish_value = ''
        self.selected_finish_label = ''
        self.finish_confirmed = False
        self.active_reference = ''
        self.active_color = ''
        self.active_finish_value = ''
        self.current_finish_options = []
        self._render_reference_cards()
        self._render_color_cards()
        self._render_finish_cards()
        self._render_selected_cards()
        self._emit_change()


# ---------------------------
# Login
# ---------------------------

class LoginWidget(QWidget):
    def __init__(self, window: 'InventoryApp', parent: QWidget | None = None):
        super().__init__(parent)
        self.window = window
        self.username_input = QLineEdit()
        self.password_input = QLineEdit()
        self._build()

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(40, 40, 40, 40)
        root.addStretch(1)

        row = QHBoxLayout()
        row.addStretch(1)
        card = QFrame()
        card.setObjectName('loginCard')
        card.setMaximumWidth(560)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(34, 30, 34, 30)
        layout.setSpacing(14)

        eyebrow = QLabel('VERTIX INTELIGENCE')
        eyebrow.setObjectName('heroEyebrow')
        signature = QLabel('Michelle Calçados')
        signature.setObjectName('brandSignature')
        title = QLabel('Central operacional')
        title.setObjectName('loginTitle')
        subtitle = QLabel('Acesse o setor autorizado para consultar estoque, lançar produção, acompanhar saídas e operar a IA com dados reais.')
        subtitle.setObjectName('loginSubtitle')
        subtitle.setWordWrap(True)
        layout.addWidget(eyebrow)
        layout.addWidget(signature)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        self.username_input.setPlaceholderText('Login do setor')
        self.password_input.setPlaceholderText('Senha')
        self.password_input.setEchoMode(QLineEdit.Password)
        layout.addWidget(self._field('Login', self.username_input))
        layout.addWidget(self._field('Senha', self.password_input))

        button = QPushButton('Entrar no sistema')
        button.setObjectName('primaryButton')
        button.clicked.connect(self._login)
        layout.addWidget(button)

        helper = QLabel('O atalho oculto do modo Carvalho continua preservado e restrito ao fluxo administrativo.')
        helper.setObjectName('softInfoLabel')
        helper.setWordWrap(True)
        layout.addWidget(helper)

        row.addWidget(card)
        row.addStretch(1)
        root.addLayout(row)
        root.addStretch(1)
        self.username_input.returnPressed.connect(self._login)
        self.password_input.returnPressed.connect(self._login)

    def _field(self, label: str, widget: QWidget) -> QWidget:
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        title = QLabel(label)
        title.setObjectName('fieldLabel')
        layout.addWidget(title)
        layout.addWidget(widget)
        return container

    def _login(self) -> None:
        user = self.window.service.authenticate(self.username_input.text(), self.password_input.text())
        if not user:
            self.window.notify_error('Acesso negado', 'Login ou senha inválidos.')
            self.password_input.clear()
            self.password_input.setFocus()
            return
        self.password_input.clear()
        self.window.open_module_for_user(user)


# ---------------------------
# Dialogs
# ---------------------------

class FullSheetDialog(QDialog):
    def __init__(self, service: InventoryService, parent: QWidget | None = None):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle('Ficha completa')
        self.setModal(True)
        self.setMinimumWidth(540)
        self.spins: Dict[str, QSpinBox] = {}
        self._build()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 20)
        layout.setSpacing(14)
        info = QLabel('Confira a distribuição padrão da ficha completa antes de lançar a produção.')
        info.setWordWrap(True)
        info.setObjectName('sectionSubtitle')
        layout.addWidget(info)

        grid = QGridLayout()
        grid.setSpacing(10)
        defaults = self.service.get_full_sheet_defaults()
        for index, size in enumerate(ALLOWED_SIZES):
            card = QFrame()
            card.setObjectName('fieldCard')
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(14, 12, 14, 12)
            card_layout.setSpacing(6)
            title = QLabel(size)
            title.setObjectName('fieldLabel')
            spin = QSpinBox()
            spin.setRange(0, 500)
            spin.setValue(safe_int(defaults.get(size)))
            self.spins[size] = spin
            card_layout.addWidget(title)
            card_layout.addWidget(spin)
            grid.addWidget(card, 0, index)
        layout.addLayout(grid)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton('Cancelar')
        cancel.setObjectName('ghostButton')
        ok = QPushButton('Aplicar ficha completa')
        ok.setObjectName('primaryButton')
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        layout.addLayout(buttons)

    def get_payload(self) -> Dict[str, int]:
        return {size: safe_int(spin.value()) for size, spin in self.spins.items()}


class DeletedProductionTrashDialog(QDialog):
    def __init__(self, window: 'InventoryApp', parent: QWidget | None = None):
        super().__init__(parent)
        self.window = window
        self.service = window.service
        self.setWindowTitle('Lixeira administrativa')
        self.setModal(True)
        self.resize(1040, 620)
        self.table = ModernTable(['Data', 'Hora', 'Referência', 'Material', 'Lançamento', 'Total', 'Grade'])
        self.info_label = QLabel('Selecione um lançamento apagado para restaurar ou excluir permanentemente.')
        self.info_label.setObjectName('sectionSubtitle')
        self._rows: List[Dict[str, Any]] = []
        self._build()
        self.refresh_data()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)
        title = QLabel('Lixeira administrativa premium')
        title.setObjectName('sectionTitle')
        subtitle = QLabel('Restaure lotes apagados ou exclua definitivamente da base operacional.')
        subtitle.setObjectName('sectionSubtitle')
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(self.info_label)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        restore = QPushButton('Restaurar')
        restore.setObjectName('primaryButton')
        purge = QPushButton('Excluir permanente')
        purge.setObjectName('dangerButton')
        purge_all = QPushButton('Esvaziar lixeira')
        purge_all.setObjectName('ghostButton')
        close_btn = QPushButton('Fechar')
        close_btn.setObjectName('ghostButton')
        restore.clicked.connect(self.restore_selected)
        purge.clicked.connect(self.purge_selected)
        purge_all.clicked.connect(self.purge_all)
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(restore)
        buttons.addWidget(purge)
        buttons.addWidget(purge_all)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

    def _selected_row(self) -> Optional[Dict[str, Any]]:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._rows):
            return None
        return self._rows[row]

    def refresh_data(self) -> None:
        self._rows = self.service.list_deleted_production_entries(limit=200)
        table_rows = []
        for item in self._rows:
            table_rows.append([
                item.get('date_label') or '-',
                item.get('time_label') or '-',
                item.get('reference') or '-',
                item.get('color_display') or '-',
                item.get('launch_label') or '-',
                item.get('total_label') or '-',
                item.get('grade_table_text') or '-',
            ])
        self.table.fill_rows(table_rows)

    def restore_selected(self) -> None:
        row = self._selected_row()
        if not row:
            self.window.notify_warning('Seleção necessária', 'Escolha um lote da lixeira para restaurar.')
            return
        try:
            self.service.restore_deleted_production_entry(batch_uid=row.get('batch_uid') or '', restored_by=self.window.current_username())
            self.window.notify_success('Lote restaurado', 'O lançamento voltou para a operação.')
            self.refresh_data()
            self.window.refresh_current_module()
        except Exception as exc:
            self.window.notify_error('Falha ao restaurar', str(exc))

    def purge_selected(self) -> None:
        row = self._selected_row()
        if not row:
            self.window.notify_warning('Seleção necessária', 'Escolha um lote da lixeira para excluir.')
            return
        if QMessageBox.question(self, 'Excluir permanentemente', 'Essa ação remove o lote definitivamente. Continuar?') != QMessageBox.Yes:
            return
        try:
            self.service.purge_deleted_production_trash(batch_uid=row.get('batch_uid') or '', purged_by=self.window.current_username())
            self.window.notify_success('Lote excluído', 'O lote foi removido permanentemente da lixeira.')
            self.refresh_data()
            self.window.refresh_current_module()
        except Exception as exc:
            self.window.notify_error('Falha ao excluir', str(exc))

    def purge_all(self) -> None:
        if QMessageBox.question(self, 'Esvaziar lixeira', 'Deseja excluir permanentemente todos os lotes apagados?') != QMessageBox.Yes:
            return
        try:
            self.service.purge_deleted_production_trash(purge_all=True, purged_by=self.window.current_username())
            self.window.notify_success('Lixeira esvaziada', 'Todos os lotes apagados foram removidos permanentemente.')
            self.refresh_data()
            self.window.refresh_current_module()
        except Exception as exc:
            self.window.notify_error('Falha ao esvaziar lixeira', str(exc))


class MichelleChatDialog(QDialog):
    def __init__(self, window: 'InventoryApp', context: Optional[Dict[str, Any]] = None, parent: QWidget | None = None):
        super().__init__(parent)
        self.window = window
        self.service = window.service
        self.context = dict(context or {})
        self.setWindowTitle('iTeligence Michelle')
        self.resize(860, 680)
        self.history = QTextEdit()
        self.history.setReadOnly(True)
        self.history.setObjectName('chatHistory')
        self.input = QPlainTextEdit()
        self.input.setPlaceholderText('Escreva sua pergunta operacional para a IA...')
        self.input.setMaximumHeight(120)
        self.context_label = QLabel()
        self.context_label.setObjectName('softInfoLabel')
        self.send_button = QPushButton('Enviar para a IA')
        self.send_button.setObjectName('primaryButton')
        self.clear_button = QPushButton('Limpar')
        self.clear_button.setObjectName('ghostButton')
        self._build()
        self._load_history()
        self._refresh_context_badge()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        title = QLabel('Chat operacional com a IA')
        title.setObjectName('sectionTitle')
        subtitle = QLabel('A IA foi refinada para responder com foco em estoque, produção, integração e prioridades da fábrica.')
        subtitle.setObjectName('sectionSubtitle')
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(self.context_label)
        layout.addWidget(self.history, 1)
        layout.addWidget(self.input)
        buttons = QHBoxLayout()
        buttons.addWidget(self.clear_button)
        buttons.addStretch(1)
        buttons.addWidget(self.send_button)
        layout.addLayout(buttons)
        self.send_button.clicked.connect(self._on_send)
        self.clear_button.clicked.connect(self.input.clear)

    def _refresh_context_badge(self) -> None:
        module_name = str(self.context.get('module') or self.window.current_module_name or 'stock')
        selection = self.context.get('selection') or {}
        bits = [MODULE_META.get(module_name, MODULE_META['stock'])['title']]
        if selection:
            for key in ('reference', 'base_color', 'finish_label'):
                value = str(selection.get(key) or '').strip()
                if value:
                    bits.append(value)
        self.context_label.setText('Contexto atual: ' + ' • '.join(bits))

    def _load_history(self) -> None:
        messages = self.service.list_ai_chat_messages(limit=60)
        self.history.clear()
        if not messages:
            self._append_message('assistant', 'IA pronta para conversar. Faça uma pergunta operacional.')
            return
        for item in messages:
            role = str(item.get('role') or 'assistant')
            content = str(item.get('content') or '').strip()
            if content:
                self._append_message(role, content, created_at=str(item.get('created_at') or ''))

    def _append_message(self, role: str, content: str, created_at: str = '') -> None:
        color = '#4c8cff' if role == 'user' else '#1b2736'
        label = 'Você' if role == 'user' else 'IA'
        stamp = format_datetime_short(created_at) if created_at else ''
        text = html.escape(content).replace('\n', '<br>')
        block = f'''
        <div style="margin:10px 0; {'text-align:right;' if role == 'user' else 'text-align:left;'}">
          <div style="display:inline-block; max-width:78%; background:{color}; color:#eef6ff; border:1px solid #2f4864; border-radius:16px; padding:12px 14px;">
            <div style="font-size:11px; opacity:.78; margin-bottom:6px;">{label}{(' • ' + stamp) if stamp else ''}</div>
            <div style="font-size:13px; line-height:1.45;">{text}</div>
          </div>
        </div>
        '''
        self.history.insertHtml(block)
        self.history.moveCursor(QTextCursor.End)

    def _set_busy(self, busy: bool) -> None:
        self.send_button.setEnabled(not busy)
        self.input.setEnabled(not busy)
        self.send_button.setText('Consultando IA...' if busy else 'Enviar para a IA')

    def _build_context(self) -> Dict[str, Any]:
        context = dict(self.context or {})
        context.setdefault('module', self.window.current_module_name or 'stock')
        return context

    def _on_send(self) -> None:
        question = self.input.toPlainText().strip()
        if not question:
            self.window.notify_warning('Pergunta vazia', 'Digite sua pergunta antes de enviar para a IA.')
            return
        self._append_message('user', question)
        self.input.clear()
        self._set_busy(True)

        def success(result: Any) -> None:
            self._set_busy(False)
            answer = ''
            if isinstance(result, dict):
                answer = str(result.get('answer') or result.get('message') or '').strip()
            else:
                answer = str(result or '').strip()
            self._append_message('assistant', answer or 'A IA não retornou conteúdo nesta execução.')

        def fail(error: str) -> None:
            self._set_busy(False)
            self.window.notify_error('Falha ao consultar IA', error)

        self.window.run_in_background(
            lambda: self.service.ask_michelle(question, context=self._build_context()),
            success,
            fail,
        )


class ReportDialog(QDialog):
    def __init__(self, window: 'InventoryApp', default_type: str = 'all', parent: QWidget | None = None):
        super().__init__(parent)
        self.window = window
        self.service = window.service
        self.setWindowTitle('Relatório operacional premium')
        self.resize(1280, 860)

        self.report_type = QComboBox()
        self.report_type.addItem('Produção', 'production')
        self.report_type.addItem('Saídas', 'sales')
        self.report_type.addItem('Tudo', 'all')
        index = self.report_type.findData(default_type)
        self.report_type.setCurrentIndex(index if index >= 0 else 2)
        self.start_date = QDateEdit(QDate.currentDate())
        self.start_date.setCalendarPopup(True)
        self.start_date.setDisplayFormat('dd/MM/yyyy')
        self.end_date = QDateEdit(QDate.currentDate())
        self.end_date.setCalendarPopup(True)
        self.end_date.setDisplayFormat('dd/MM/yyyy')
        self.summary_cards: Dict[str, MetricCard] = {}
        self.timeline_chart = MultiSeriesLineChart()
        self.production_chart = HorizontalBarChart()
        self.sales_chart = HorizontalBarChart()
        self.balance_chart = HorizontalBarChart()
        self.table = ModernTable(['Data/Hora', 'Tipo', 'Referência', 'Material', 'Nº', 'Qtd', 'Usuário'])
        self.last_pdf_path = ''
        self._build()
        self.load_report()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel('Relatório operacional')
        title.setObjectName('sectionTitle')
        subtitle = QLabel('Leitura detalhada do período com gráfico melhorado, saldos, saídas e movimentações.')
        subtitle.setObjectName('sectionSubtitle')
        subtitle.setWordWrap(True)
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box, 1)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        filters.addWidget(QLabel('Tipo'))
        filters.addWidget(self.report_type)
        filters.addWidget(QLabel('De'))
        filters.addWidget(self.start_date)
        filters.addWidget(QLabel('Até'))
        filters.addWidget(self.end_date)
        load = QPushButton('Atualizar')
        load.setObjectName('primaryButton')
        load.clicked.connect(self.load_report)
        export_pdf = QPushButton('Gerar PDF')
        export_pdf.setObjectName('ghostButton')
        export_pdf.clicked.connect(self.print_report)
        filters.addWidget(load)
        filters.addWidget(export_pdf)
        header.addLayout(filters)
        layout.addLayout(header)

        metrics = QGridLayout()
        metrics.setSpacing(12)
        self.summary_cards['rows'] = MetricCard('Movimentos', '0', 'linhas no período')
        self.summary_cards['total'] = MetricCard('Pares', '0', 'volume total')
        self.summary_cards['production'] = MetricCard('Produção', '0', 'pares produzidos')
        self.summary_cards['sales'] = MetricCard('Saídas', '0', 'pares vendidos')
        self.summary_cards['reversal'] = MetricCard('Estornos', '0', 'pares estornados')
        for col, key in enumerate(('rows', 'total', 'production', 'sales', 'reversal')):
            metrics.addWidget(self.summary_cards[key], 0, col)
        layout.addLayout(metrics)

        charts_grid = QGridLayout()
        charts_grid.setSpacing(12)
        cards = []
        chart_specs = [
            ('Fluxo do período', 'Produção, saídas e estornos por dia.', self.timeline_chart),
            ('Top produção', 'Referências mais produzidas.', self.production_chart),
            ('Top saídas', 'Referências com maior saída.', self.sales_chart),
            ('Pressão de saldo', 'Variação líquida por referência.', self.balance_chart),
        ]
        for title, subtitle, widget in chart_specs:
            card = SectionCard(title, subtitle)
            card.body_layout.addWidget(widget)
            cards.append(card)
        charts_grid.addWidget(cards[0], 0, 0, 1, 2)
        charts_grid.addWidget(cards[1], 1, 0)
        charts_grid.addWidget(cards[2], 1, 1)
        charts_grid.addWidget(cards[3], 2, 0, 1, 2)
        layout.addLayout(charts_grid)
        layout.addWidget(self.table, 1)

    def _iso(self, widget: QDateEdit) -> str:
        return widget.date().toString('yyyy-MM-dd')

    def load_report(self) -> None:
        report_type = str(self.report_type.currentData() or 'all')
        charts = self.service.get_report_charts(report_type, self._iso(self.start_date), self._iso(self.end_date))
        dataset = charts.get('dataset', {})
        summary = dataset.get('summary', {})
        self.summary_cards['rows'].set_data(human_number(summary.get('row_count')), 'linhas no período')
        self.summary_cards['total'].set_data(human_number(summary.get('total_pairs')), 'volume total')
        self.summary_cards['production'].set_data(human_number(summary.get('production_total')), 'pares produzidos')
        self.summary_cards['sales'].set_data(human_number(summary.get('sales_total')), 'pares vendidos')
        self.summary_cards['reversal'].set_data(human_number(summary.get('reversal_total')), 'pares estornados')

        self.timeline_chart.set_points(charts.get('timeline_points') or [])
        self.production_chart.set_items(charts.get('top_production_points') or [])
        self.sales_chart.set_items(charts.get('top_sales_points') or [])
        self.balance_chart.set_items(charts.get('balance_points') or [])

        rows = []
        for row in dataset.get('rows', []):
            rows.append([
                format_datetime_short(str(row.get('created_at') or '')),
                MOVEMENT_LABELS.get(str(row.get('movement_type') or ''), str(row.get('movement_type') or '-')),
                row.get('reference') or '-',
                row.get('variant_label') or '-',
                row.get('size') or '-',
                safe_int(row.get('quantity')),
                row.get('created_by') or '-',
            ])
        self.table.fill_rows(rows)

    def print_report(self) -> None:
        try:
            self.last_pdf_path = self.service.build_report_pdf(
                str(self.report_type.currentData() or 'all'),
                self._iso(self.start_date),
                self._iso(self.end_date),
            )
            self.window.notify_success('PDF gerado', 'O relatório foi gerado com sucesso.')
            self.service.open_file_for_print(self.last_pdf_path)
        except Exception as exc:
            self.window.notify_error('Falha ao gerar PDF', str(exc))


# ---------------------------
# Base page
# ---------------------------

class BasePage(QWidget):
    module_name = 'stock'

    def __init__(self, window: 'InventoryApp', parent: QWidget | None = None):
        super().__init__(parent)
        self.window = window
        self.service = window.service
        self.root_layout = QVBoxLayout(self)
        self.root_layout.setContentsMargins(0, 0, 0, 0)
        self.root_layout.setSpacing(14)

    def current_username(self) -> str:
        return self.window.current_username()

    def notify_success(self, title: str, message: str) -> None:
        self.window.notify_success(title, message)

    def notify_error(self, title: str, message: str) -> None:
        self.window.notify_error(title, message)

    def notify_warning(self, title: str, message: str) -> None:
        self.window.notify_warning(title, message)

    def refresh_data(self) -> None:
        raise NotImplementedError

    def on_background_sync(self, _summary: Dict[str, Any]) -> None:
        self.refresh_data()

    def on_ai_cycle(self, _summary: Dict[str, Any]) -> None:
        self.refresh_data()

    def open_michelle_chat(self) -> None:
        dialog = MichelleChatDialog(self.window, context={'module': self.module_name, 'selection': self.get_current_selection()})
        dialog.exec()

    def get_current_selection(self) -> Dict[str, Any]:
        return {}

    def open_report_window(self) -> None:
        ReportDialog(self.window, default_type='all').exec()

    def handle_admin_delete_shortcut(self) -> None:
        return

    def sidebar_widget(self) -> QWidget | None:
        return None

    def sidebar_title(self) -> str:
        return MODULE_META.get(self.module_name, MODULE_META['stock'])['title']


# ---------------------------
# Stock page
# ---------------------------

class StockPage(BasePage):
    module_name = 'stock'

    def __init__(self, window: 'InventoryApp', parent: QWidget | None = None):
        super().__init__(window, parent)
        self.hero = GradientHeaderCard('PAINEL EXECUTIVO', 'Estoque inteligente', 'Leitura consolidada, alertas, produção recente e prioridades guiadas pela IA.')
        self.selector = VariantSelectorWidget(self.service, allow_custom_reference=True)
        self.selector.selection_changed.connect(self._selection_changed)
        self.snapshot = SnapshotCard()
        self.metric_cards: Dict[str, MetricCard] = {}
        self.flow_chart = MultiSeriesLineChart()
        self.pressure_chart = HorizontalBarChart()
        self.size_chart = SizeDistributionChart()
        self.alerts_wrap = QVBoxLayout()
        self.recommendations_wrap = QVBoxLayout()
        self.tasks_wrap = QVBoxLayout()
        self.top_produced_wrap = QVBoxLayout()
        self.top_sold_wrap = QVBoxLayout()
        self.inventory_table = ModernTable(['Ref.', 'Material', 'Total', '34', '35', '36', '37', '38', '39'])
        self.stock_filter = QLineEdit()
        self.stock_filter.setPlaceholderText('Filtrar por referência, cor ou acabamento...')
        self.stock_filter.textChanged.connect(self._apply_stock_filter)
        self._current_overview: List[Dict[str, Any]] = []
        self._build()
        self.refresh_data()

    def _build(self) -> None:
        self.root_layout.addWidget(self.hero)
        self.root_layout.addWidget(self.selector)
        self.root_layout.addWidget(self.snapshot)

        metrics_grid = QGridLayout()
        metrics_grid.setSpacing(12)
        metric_specs = [
            ('stock_total', 'Saldo atual'),
            ('production_today', 'Produção hoje'),
            ('sales_today', 'Saídas hoje'),
            ('critical', 'Itens críticos'),
            ('alerts', 'Alertas ativos'),
            ('tasks_open', 'Tarefas abertas'),
        ]
        for idx, (key, title) in enumerate(metric_specs):
            card = MetricCard(title, '0', '')
            self.metric_cards[key] = card
            metrics_grid.addWidget(card, idx // 3, idx % 3)
        self.root_layout.addLayout(metrics_grid)
        charts_grid = QGridLayout()
        charts_grid.setSpacing(12)
        card_flow = SectionCard('Fluxo dos últimos dias', 'Compare produção, saídas e estornos com um gráfico legível e mais refinado.')
        card_flow.body_layout.addWidget(self.flow_chart)
        card_pressure = SectionCard('Pressão por referência', 'Saldo atual, produção recente e saída recente em uma leitura única.')
        card_pressure.body_layout.addWidget(self.pressure_chart)
        card_size = SectionCard('Grade por numeração', 'A distribuição da numeração agora é exibida em barras consistentes e limpas.')
        card_size.body_layout.addWidget(self.size_chart)
        charts_grid.addWidget(card_flow, 0, 0, 1, 2)
        charts_grid.addWidget(card_pressure, 1, 0)
        charts_grid.addWidget(card_size, 1, 1)
        self.root_layout.addLayout(charts_grid)

        lists_grid = QGridLayout()
        lists_grid.setSpacing(12)
        lists_grid.addWidget(self._wrap_list_card('Central de alertas', 'Ruptura, saldo negativo, falhas de sincronização e prioridades altas.', self.alerts_wrap), 0, 0)
        lists_grid.addWidget(self._wrap_list_card('Recomendações da IA', 'Prioridades de produção com justificativa operacional clara.', self.recommendations_wrap), 0, 1)
        lists_grid.addWidget(self._wrap_list_card('Tarefas internas do dia', 'Organize pendências rápidas sem sair do painel.', self.tasks_wrap, add_task=True), 1, 0)
        lists_grid.addWidget(self._wrap_list_card('Top referências produzidas', 'Maiores volumes recentes para leitura rápida do ritmo da fábrica.', self.top_produced_wrap), 1, 1)
        lists_grid.addWidget(self._wrap_list_card('Top referências vendidas', 'Referências com maior saída recente e maior pressão sobre o estoque.', self.top_sold_wrap), 2, 0, 1, 2)
        self.root_layout.addLayout(lists_grid)

        inventory_card = SectionCard('Leitura consolidada do estoque', 'Filtro rápido por referência, cor e acabamento com seleção direta para análise.')
        inventory_card.body_layout.addWidget(self.stock_filter)
        inventory_card.body_layout.addWidget(self.inventory_table)
        self.root_layout.addWidget(inventory_card)
        self.root_layout.addStretch(1)

    def _wrap_list_card(self, title: str, subtitle: str, target_layout: QVBoxLayout, add_task: bool = False) -> QWidget:
        card = SectionCard(title, subtitle)
        target_layout.setSpacing(10)
        target_layout.setContentsMargins(0, 0, 0, 0)
        if add_task:
            top = QHBoxLayout()
            self.add_task_input = QLineEdit()
            self.add_task_input.setPlaceholderText('Digite uma tarefa rápida e pressione adicionar...')
            self.add_task_input.returnPressed.connect(self.add_task)
            add_btn = QPushButton('Nova tarefa')
            add_btn.setObjectName('primaryButton')
            add_btn.clicked.connect(self.add_task)
            top.addWidget(self.add_task_input, 1)
            top.addWidget(add_btn)
            card.body_layout.addLayout(top)
        wrapper = QWidget()
        wrapper.setLayout(target_layout)
        card.body_layout.addWidget(wrapper)
        return card

    def _selection_changed(self, selection: Dict[str, Any]) -> None:
        self.refresh_snapshot(selection)
        self._apply_stock_filter()

    def get_current_selection(self) -> Dict[str, Any]:
        return self.selector.get_selection()

    def refresh_snapshot(self, selection: Optional[Dict[str, Any]] = None) -> None:
        selection = selection or self.selector.get_selection()
        if selection.get('reference') and selection.get('base_color'):
            snapshot = self.service.get_variant_snapshot(selection.get('reference'), selection.get('base_color'), selection.get('finish'))
        else:
            points = {size: 0 for size in ALLOWED_SIZES}
            snapshot = {
                'variant_label': 'Nenhum item selecionado',
                'matrix': points,
                'total_pairs': 0,
                'produced_today': 0,
                'sold_today': 0,
                'reversed_today': 0,
                'negative_sizes': [],
            }
        self.snapshot.update_snapshot(snapshot)
        self.size_chart.set_distribution(self.service.get_stock_size_distribution(selection.get('reference'), selection.get('base_color'), selection.get('finish')))

    def _apply_stock_filter(self) -> None:
        text = self.stock_filter.text().strip().lower()
        selection = self.selector.get_selection()
        rows = self._current_overview
        filtered = []
        for item in rows:
            haystack = ' '.join(
                [
                    str(item.get('reference') or ''),
                    str(item.get('base_color') or ''),
                    str(item.get('finish_display') or item.get('finish') or ''),
                ]
            ).lower()
            if selection.get('reference') and str(item.get('reference') or '').strip().upper() != selection.get('reference'):
                continue
            if selection.get('base_color') and str(item.get('base_color') or '').strip() != selection.get('base_color'):
                continue
            if selection.get('finish') and str(item.get('finish') or '').strip() != selection.get('finish'):
                continue
            if text and text not in haystack:
                continue
            filtered.append(item)
        table_rows = []
        for item in filtered[:80]:
            matrix = item.get('matrix') or {}
            if not matrix:
                try:
                    snapshot = self.service.get_variant_snapshot(item.get('reference'), item.get('base_color'), item.get('finish'))
                    matrix = snapshot.get('matrix') or {}
                except Exception:
                    matrix = {}
            material = item.get('color_display') or item.get('material_label') or item.get('variant_label') or '-'
            table_rows.append([
                item.get('reference') or '-',
                material,
                safe_int(item.get('total_pairs')),
                safe_int(matrix.get('34')),
                safe_int(matrix.get('35')),
                safe_int(matrix.get('36')),
                safe_int(matrix.get('37')),
                safe_int(matrix.get('38')),
                safe_int(matrix.get('39')),
            ])
        self.inventory_table.fill_rows(table_rows)

    def _render_alerts(self, alerts: List[Dict[str, Any]]) -> None:
        clear_layout(self.alerts_wrap)
        if not alerts:
            self.alerts_wrap.addWidget(EmptyStateWidget('Sem alertas críticos agora', 'O painel não encontrou rupturas críticas neste momento.', compact=True))
            return
        for item in alerts[:8]:
            card = ListCard(str(item.get('title') or item.get('variant_label') or 'Alerta'), str(item.get('message') or ''), badge=str(item.get('source') or ''), severity=str(item.get('severity') or 'medium'))
            self.alerts_wrap.addWidget(card)

    def _render_recommendations(self, recommendations: List[Dict[str, Any]]) -> None:
        clear_layout(self.recommendations_wrap)
        if not recommendations:
            self.recommendations_wrap.addWidget(EmptyStateWidget('IA aguardando leitura', 'Ainda não há recomendações ativas para este período.', compact=True))
            return
        for item in recommendations[:6]:
            title = str(item.get('variant_label') or item.get('reference') or 'Recomendação')
            explanation = str(item.get('explanation') or item.get('message') or 'Sem justificativa detalhada.')
            suggested = safe_int(item.get('suggested_quantity'))
            badge = f'{suggested} pares' if suggested else f"Confiança {safe_int(item.get('confidence'))}%"
            severity = str(item.get('urgency') or item.get('severity') or 'medium')
            card = ListCard(title, explanation, badge=badge, severity=severity)
            self.recommendations_wrap.addWidget(card)

    def _render_tasks(self, tasks: List[Dict[str, Any]]) -> None:
        clear_layout(self.tasks_wrap)
        if not tasks:
            self.tasks_wrap.addWidget(EmptyStateWidget('Sem tarefas abertas', 'Tudo certo por aqui. Você pode criar uma nova tarefa rápida.', compact=True))
            return
        for item in tasks[:10]:
            card = TaskItemCard(item)
            card.toggled.connect(self._toggle_task)
            card.deleted.connect(self._delete_task)
            self.tasks_wrap.addWidget(card)

    def _render_top_list(self, layout: QVBoxLayout, items: List[Dict[str, Any]], empty_title: str) -> None:
        clear_layout(layout)
        if not items:
            layout.addWidget(EmptyStateWidget(empty_title, 'Ainda não há dados relevantes no período.', compact=True))
            return
        for item in items[:8]:
            title = str(item.get('label') or item.get('reference') or '-')
            value = safe_int(item.get('value') or item.get('total_pairs'))
            subtitle = item.get('subtitle') or f'{human_number(value)} pares no período.'
            card = ListCard(title, str(subtitle), badge=str(value), severity='positive')
            layout.addWidget(card)

    def _toggle_task(self, task_id: str, done: bool) -> None:
        try:
            self.service.toggle_internal_task(task_id, done)
            self.refresh_data()
        except Exception as exc:
            self.notify_error('Falha ao atualizar tarefa', str(exc))

    def _delete_task(self, task_id: str) -> None:
        try:
            self.service.delete_internal_task(task_id)
            self.refresh_data()
        except Exception as exc:
            self.notify_error('Falha ao remover tarefa', str(exc))

    def add_task(self) -> None:
        title = self.add_task_input.text().strip()
        if not title:
            self.notify_warning('Tarefa vazia', 'Digite o título da tarefa antes de adicionar.')
            return
        try:
            self.service.add_internal_task(title)
            self.add_task_input.clear()
            self.refresh_data()
            self.notify_success('Tarefa criada', 'A tarefa foi adicionada ao painel.')
        except Exception as exc:
            self.notify_error('Falha ao criar tarefa', str(exc))

    def run_ai_now(self) -> None:
        self.window.run_ai_cycle_manual()

    def refresh_data(self) -> None:
        dashboard = self.service.get_executive_dashboard()
        metrics = dashboard.get('summary_cards', {})
        tones = {
            'critical': 'critical',
            'alerts': 'high',
            'tasks_open': 'medium',
        }
        for key, card in self.metric_cards.items():
            payload = metrics.get(key, {})
            card.set_data(human_number(payload.get('value')), str(payload.get('subtitle') or ''), tones.get(key, 'default'))
        selection = self.selector.get_selection()
        self.refresh_snapshot(selection)
        self.flow_chart.set_points(dashboard.get('timeline') or [])
        self.pressure_chart.set_items(dashboard.get('pressure') or [])
        self._render_alerts(dashboard.get('alerts') or [])
        self._render_recommendations(dashboard.get('recommendations') or [])
        self._render_tasks(dashboard.get('tasks') or [])
        self._render_top_list(self.top_produced_wrap, dashboard.get('top_produced') or [], 'Sem produção recente')
        self._render_top_list(self.top_sold_wrap, dashboard.get('top_sold') or [], 'Sem saída recente')
        self._current_overview = self.service.get_stock_overview()
        self._apply_stock_filter()

        ai_runtime = dashboard.get('ai_runtime', {})
        integration = dashboard.get('integration', {})
        eyebrow = f"{ai_runtime.get('label') or 'IA local'} • {integration.get('source_name') or 'UpSeller'}"
        summary = f"Integração: {integration.get('message') or 'sem leitura'} • IA: {ai_runtime.get('details') or 'modo operacional'}"
        self.hero.set_data(eyebrow, 'Estoque inteligente', summary)


# ---------------------------
# Production page
# ---------------------------

class ProductionPage(BasePage):
    module_name = 'production'

    def __init__(self, window: 'InventoryApp', parent: QWidget | None = None):
        super().__init__(window, parent)
        self.hero = GradientHeaderCard('SETOR OPERACIONAL', 'Setor de Produção', 'Lançamento rápido, seleção guiada na lateral e conferência premium do lote antes do registro.')
        self.selector = VariantSelectorWidget(
            self.service,
            allow_custom_reference=True,
            compact=True,
            progressive=True,
            title_text='Seleção operacional',
            subtitle_text='Referência, cor e acabamento ficam concentrados na lateral em cards rápidos.',
        )
        self.selector.selection_changed.connect(lambda _selection: self._refresh_projection())
        self.size_spins: Dict[str, QSpinBox] = {}
        self.total_label = QLabel('0 pares')
        self.total_label.setObjectName('heroValue')
        self.projection_label = QLabel('Preencha a grade e registre a produção.')
        self.projection_label.setObjectName('sectionSubtitle')
        self.recent_table = ModernTable(['Data', 'Hora', 'Ref.', 'Material', 'Lançamento', 'Total', 'Grade'])
        self.delete_button = QPushButton('Remover selecionado')
        self.delete_button.setObjectName('dangerButton')
        self.delete_button.clicked.connect(self.delete_selected_production)
        self._recent_rows: List[Dict[str, Any]] = []
        self._build()
        self.refresh_data()

    def sidebar_widget(self) -> QWidget | None:
        return self.selector

    def sidebar_title(self) -> str:
        return 'Setor de Produção'

    def _build(self) -> None:
        self.root_layout.addWidget(self.hero)

        entry_card = SectionCard('Lançamento de produção', 'A seleção operacional foi movida para a lateral. Aqui ficam apenas a grade, projeção e ações da produção.')
        top_info = QHBoxLayout()
        info_left = QVBoxLayout()
        info_left.addWidget(self.total_label)
        info_left.addWidget(self.projection_label)
        top_info.addLayout(info_left, 1)
        buttons = QHBoxLayout()
        register = QPushButton('Registrar produção')
        register.setObjectName('primaryButton')
        register.clicked.connect(self.register_production)
        full_sheet = QPushButton('Ficha completa')
        full_sheet.setObjectName('ghostButton')
        full_sheet.clicked.connect(self.open_full_sheet)
        clear_btn = QPushButton('Limpar grade')
        clear_btn.setObjectName('ghostButton')
        clear_btn.clicked.connect(self.clear_form)
        buttons.addWidget(register)
        buttons.addWidget(full_sheet)
        buttons.addWidget(clear_btn)
        top_info.addLayout(buttons)
        entry_card.body_layout.addLayout(top_info)

        grid = QGridLayout()
        grid.setSpacing(10)
        for idx, size in enumerate(ALLOWED_SIZES):
            card = QFrame()
            card.setObjectName('fieldCard')
            layout = QVBoxLayout(card)
            layout.setContentsMargins(14, 12, 14, 12)
            layout.setSpacing(6)
            title = QLabel(size)
            title.setObjectName('fieldLabel')
            spin = QSpinBox()
            spin.setRange(0, 500)
            spin.valueChanged.connect(self._update_total)
            spin.valueChanged.connect(self._refresh_projection)
            self.size_spins[size] = spin
            layout.addWidget(title)
            layout.addWidget(spin)
            grid.addWidget(card, 0, idx)
        entry_card.body_layout.addLayout(grid)
        self.root_layout.addWidget(entry_card)

        recent_card = SectionCard('Últimas produções', 'Lotes agrupados por lançamento, prontos para auditoria e remoção administrativa.')
        controls = QHBoxLayout()
        self.delete_button.setVisible(False)
        trash = QPushButton('Lixeira')
        trash.setObjectName('ghostButton')
        trash.clicked.connect(self.open_deleted_production_trash)
        controls.addWidget(self.delete_button)
        controls.addWidget(trash)
        controls.addStretch(1)
        recent_card.body_layout.addLayout(controls)
        recent_card.body_layout.addWidget(self.recent_table)
        self.root_layout.addWidget(recent_card)
        self.root_layout.addStretch(1)

    def get_current_selection(self) -> Dict[str, Any]:
        return self.selector.get_selection()

    def _update_total(self) -> None:
        total = sum(spin.value() for spin in self.size_spins.values())
        self.total_label.setText(f'{human_number(total)} pares')

    def _refresh_projection(self) -> None:
        selection = self.selector.get_selection()
        total = sum(spin.value() for spin in self.size_spins.values())
        if selection.get('reference') and selection.get('base_color'):
            snapshot = self.service.get_variant_snapshot(selection.get('reference'), selection.get('base_color'), selection.get('finish'))
            future_total = safe_int(snapshot.get('total_pairs')) + total
            label = snapshot.get('variant_label') or selection.get('reference')
            self.projection_label.setText(f'{label} • saldo atual {human_number(snapshot.get("total_pairs"))} • saldo projetado {human_number(future_total)}')
        elif selection.get('reference'):
            self.projection_label.setText(f'{selection.get("reference")} confirmada • escolha a cor base na lateral para continuar.')
        else:
            self.projection_label.setText('Use a seleção operacional da lateral para escolher referência, cor e acabamento antes de lançar a grade.')

    def clear_form(self) -> None:
        for spin in self.size_spins.values():
            spin.setValue(0)
        self._update_total()
        self._refresh_projection()

    def register_production(self) -> None:
        selection = self.selector.get_selection()
        if not selection.get('reference') or not selection.get('base_color'):
            self.notify_warning('Seleção incompleta', 'Escolha referência e cor base antes de registrar a produção.')
            return
        quantities = {size: spin.value() for size, spin in self.size_spins.items()}
        if sum(quantities.values()) <= 0:
            self.notify_warning('Grade vazia', 'Informe ao menos uma quantidade maior que zero.')
            return
        try:
            self.service.register_production(
                selection.get('reference'),
                selection.get('base_color'),
                selection.get('finish'),
                quantities,
                created_by=self.current_username(),
                is_full_sheet=False,
            )
            self.notify_success('Produção registrada', 'O lote foi lançado com sucesso na operação.')
            self.clear_form()
            self.selector.clear()
            self.refresh_data()
        except Exception as exc:
            self.notify_error('Falha ao registrar produção', str(exc))

    def open_full_sheet(self) -> None:
        dialog = FullSheetDialog(self.service, self)
        if dialog.exec() != QDialog.Accepted:
            return
        selection = self.selector.get_selection()
        if not selection.get('reference') or not selection.get('base_color'):
            self.notify_warning('Seleção incompleta', 'Escolha referência e cor base antes de lançar a ficha completa.')
            return
        try:
            self.service.register_production(
                selection.get('reference'),
                selection.get('base_color'),
                selection.get('finish'),
                dialog.get_payload(),
                created_by=self.current_username(),
                is_full_sheet=True,
            )
            self.notify_success('Ficha completa lançada', 'A ficha completa foi registrada com sucesso.')
            self.clear_form()
            self.selector.clear()
            self.refresh_data()
        except Exception as exc:
            self.notify_error('Falha ao lançar ficha completa', str(exc))

    def _selected_recent_entry(self) -> Optional[Dict[str, Any]]:
        row = self.recent_table.currentRow()
        if row < 0 or row >= len(self._recent_rows):
            return None
        return self._recent_rows[row]

    def delete_selected_production(self) -> None:
        if not self.window.admin_mode:
            self.notify_warning('Acesso restrito', 'A remoção de produção está restrita ao modo Carvalho.')
            return
        row = self._selected_recent_entry()
        if not row:
            self.notify_warning('Seleção necessária', 'Escolha um lote de produção para remover.')
            return
        if QMessageBox.question(self, 'Remover produção', 'Deseja remover este lançamento da operação?') != QMessageBox.Yes:
            return
        try:
            self.service.reverse_production_entry(row.get('id'), reversed_by=self.current_username(), extra_note='Removido pelo modo Carvalho')
            self.notify_success('Lote removido', 'O lançamento foi movido para a lixeira administrativa.')
            self.refresh_data()
        except Exception as exc:
            self.notify_error('Falha ao remover produção', str(exc))

    def open_deleted_production_trash(self) -> None:
        if not self.window.admin_mode:
            self.notify_warning('Acesso restrito', 'A lixeira administrativa está restrita ao modo Carvalho.')
            return
        dialog = DeletedProductionTrashDialog(self.window, self)
        dialog.exec()
        self.refresh_data()

    def refresh_data(self) -> None:
        self._recent_rows = self.service.list_recent_production(limit=80, grouped=True)
        table_rows = []
        for item in self._recent_rows:
            table_rows.append([
                item.get('date_label') or '-',
                item.get('time_label') or '-',
                item.get('reference') or '-',
                item.get('color_display') or '-',
                item.get('launch_label') or '-',
                item.get('total_label') or '-',
                item.get('grade_table_text') or '-',
            ])
        self.recent_table.fill_rows(table_rows)
        self.delete_button.setVisible(self.window.admin_mode)
        self._update_total()
        self._refresh_projection()
        metrics = self.service.get_dashboard_metrics()
        self.hero.set_data(
            'SETOR OPERACIONAL',
            'Setor de Produção',
            f"Produção hoje: {human_number(metrics.get('production_today'))} • Variantes ativas: {human_number(metrics.get('variants_count'))}",
        )

    def handle_admin_delete_shortcut(self) -> None:
        if self.window.admin_mode:
            self.delete_selected_production()


# ---------------------------
# Integration page
# ---------------------------
# Integration page
# ---------------------------

class IntegrationPage(BasePage):
    module_name = 'integration'

    def __init__(self, window: 'InventoryApp', parent: QWidget | None = None):
        super().__init__(window, parent)
        self.hero = GradientHeaderCard('UPSELLER CONNECT', 'UpSeller / Saída', 'Configuração local, URL segura, sincronização e leitura do histórico de integração.')
        self.enabled_check = QCheckBox('Integração habilitada')
        self.folder_input = QLineEdit()
        self.url_input = QLineEdit()
        self.url_enabled_check = QCheckBox('Ativar leitura por URL segura')
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(5, 3600)
        self.interval_spin.setSuffix(' s')
        self.status_cards: Dict[str, MetricCard] = {}
        self.connection_pill = InfoPill('Aguardando leitura', 'medium')
        self.jobs_table = ModernTable(['Data', 'Estado', 'Arquivos', 'Importados', 'Duplicados', 'Mensagem'])
        self.sales_table = ModernTable(['Atualizado', 'Pedido', 'Status', 'Ref.', 'Material', 'Num.', 'Qtd'])
        self.logs_table = ModernTable(['Data', 'Fonte', 'Status', 'Mensagem', 'Payload'])
        self._build()
        self._load_form_from_config()
        self.refresh_data()

    def _build(self) -> None:
        self.root_layout.addWidget(self.hero)

        config_card = SectionCard('Configuração da integração', 'Tudo foi reorganizado para uma tela mais limpa, coerente e estável.')
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setFormAlignment(Qt.AlignTop)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(12)
        folder_row = QWidget()
        folder_layout = QHBoxLayout(folder_row)
        folder_layout.setContentsMargins(0, 0, 0, 0)
        folder_layout.setSpacing(8)
        folder_layout.addWidget(self.folder_input, 1)
        choose = QPushButton('Escolher pasta')
        choose.setObjectName('ghostButton')
        choose.clicked.connect(self.choose_folder)
        folder_layout.addWidget(choose)
        form.addRow('Status', self.enabled_check)
        form.addRow('Pasta monitorada', folder_row)
        form.addRow('URL segura', self.url_input)
        form.addRow('', self.url_enabled_check)
        form.addRow('Intervalo de varredura', self.interval_spin)
        config_card.body_layout.addLayout(form)
        action_row = QHBoxLayout()
        save_btn = QPushButton('Salvar configuração')
        save_btn.setObjectName('primaryButton')
        save_btn.clicked.connect(self.save_config)
        test_btn = QPushButton('Testar conexão')
        test_btn.setObjectName('ghostButton')
        test_btn.clicked.connect(self.run_connection_test)
        sync_btn = QPushButton('Sincronizar agora')
        sync_btn.setObjectName('ghostButton')
        sync_btn.clicked.connect(self.run_sync_now)
        action_row.addWidget(save_btn)
        action_row.addWidget(test_btn)
        action_row.addWidget(sync_btn)
        action_row.addWidget(self.connection_pill)
        action_row.addStretch(1)
        config_card.body_layout.addLayout(action_row)
        self.root_layout.addWidget(config_card)

        metrics_grid = QGridLayout()
        metrics_grid.setSpacing(12)
        specs = [
            ('imported', 'Importados'),
            ('duplicates', 'Duplicados'),
            ('reversed', 'Estornos'),
            ('skipped', 'Ignorados'),
        ]
        for idx, (key, title) in enumerate(specs):
            card = MetricCard(title, '0', '')
            self.status_cards[key] = card
            metrics_grid.addWidget(card, 0, idx)
        self.root_layout.addLayout(metrics_grid)

        jobs_card = SectionCard('Últimas sincronizações', 'Leitura consolidada do histórico de jobs executados.')
        jobs_card.body_layout.addWidget(self.jobs_table)
        sales_card = SectionCard('Saídas importadas', 'Movimentações recebidas da UpSeller e refletidas no sistema.')
        sales_card.body_layout.addWidget(self.sales_table)
        logs_card = SectionCard('Logs da integração', 'Mensagens técnicas úteis para auditoria operacional.')
        logs_card.body_layout.addWidget(self.logs_table)
        self.root_layout.addWidget(jobs_card)
        self.root_layout.addWidget(sales_card)
        self.root_layout.addWidget(logs_card)
        self.root_layout.addStretch(1)

    def choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, 'Escolher pasta monitorada')
        if folder:
            self.folder_input.setText(folder)

    def _payload_from_form(self) -> Dict[str, Any]:
        config = self.service.get_sync_config()
        config['enabled'] = self.enabled_check.isChecked()
        config['watch_folder'] = self.folder_input.text().strip()
        config['source_url'] = self.url_input.text().strip()
        config['source_url_enabled'] = self.url_enabled_check.isChecked()
        config['scan_interval_seconds'] = int(self.interval_spin.value())
        return config

    def _load_form_from_config(self) -> None:
        config = self.service.get_sync_config()
        self.enabled_check.setChecked(bool(config.get('enabled', True)))
        self.folder_input.setText(str(config.get('watch_folder') or ''))
        self.url_input.setText(str(config.get('source_url') or ''))
        self.url_enabled_check.setChecked(bool(config.get('source_url_enabled', False)))
        self.interval_spin.setValue(max(5, safe_int(config.get('scan_interval_seconds') or 20)))

    def save_config(self) -> None:
        try:
            self.service.save_sync_config(self._payload_from_form())
            self.window.reschedule_background_sync()
            self.notify_success('Configuração salva', 'A integração foi atualizada com sucesso.')
            self.refresh_data()
        except Exception as exc:
            self.notify_error('Falha ao salvar configuração', str(exc))

    def run_connection_test(self) -> None:
        def success(result: Any) -> None:
            connected = bool((result or {}).get('connected'))
            severity = 'positive' if connected else 'high'
            self.connection_pill.set_data(str((result or {}).get('message') or 'Teste concluído'), severity)
            self.refresh_data()

        self.window.run_in_background(self.service.test_sync_connection, success, lambda error: self.notify_error('Falha no teste', error))

    def run_sync_now(self) -> None:
        self.window.run_background_sync_manual()

    def refresh_data(self) -> None:
        status = self.service.get_integration_status()
        summary = self.service.get_last_sync_summary() or {}
        connection = self.service.get_connection_summary()
        self.connection_pill.set_data(str(status.get('message') or 'Sem leitura'), 'positive' if bool(connection.get('connected')) else 'high')
        self.status_cards['imported'].set_data(human_number(status.get('imported_records')), 'registros importados', 'default')
        self.status_cards['duplicates'].set_data(human_number(status.get('duplicated_records')), 'linhas duplicadas', 'medium')
        self.status_cards['reversed'].set_data(human_number(status.get('reversed_records')), 'registros estornados', 'high')
        self.status_cards['skipped'].set_data(human_number(status.get('skipped_records')), 'linhas ignoradas', 'default')
        self.hero.set_data(
            connection.get('method_label') or 'UpSeller',
            'UpSeller / Saída',
            str(status.get('message') or summary.get('message') or 'Aguardando primeira sincronização.'),
        )
        jobs_rows = []
        for item in self.service.list_sync_jobs(limit=80):
            jobs_rows.append([
                format_datetime_short(str(item.get('created_at') or item.get('finished_at') or '')),
                item.get('state') or item.get('status') or '-',
                safe_int(item.get('scanned_files') or item.get('files_count')),
                safe_int(item.get('imported_records')),
                safe_int(item.get('duplicated_records')),
                item.get('message') or '-',
            ])
        self.jobs_table.fill_rows(jobs_rows)

        sales_rows = []
        for item in self.service.list_external_sales(limit=120):
            sales_rows.append([
                format_datetime_short(str(item.get('updated_at') or '')),
                item.get('sale_number') or item.get('sale_uid') or '-',
                item.get('sale_status') or '-',
                item.get('reference') or '-',
                item.get('variant_label') or '-',
                item.get('size') or '-',
                safe_int(item.get('quantity')),
            ])
        self.sales_table.fill_rows(sales_rows)

        log_rows = []
        for item in self.service.list_integration_logs(limit=120):
            payload = item.get('payload') if isinstance(item.get('payload'), dict) else {}
            payload_summary = ', '.join(f'{key}={payload[key]}' for key in list(payload.keys())[:3]) if payload else '-'
            log_rows.append([
                format_datetime_short(str(item.get('created_at') or '')),
                item.get('source_name') or '-',
                item.get('status') or '-',
                item.get('message') or '-',
                payload_summary,
            ])
        self.logs_table.fill_rows(log_rows)


# ---------------------------
# Main window
# ---------------------------

class InventoryApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.service = InventoryService()
        self.current_user: Dict[str, Any] | None = None
        self.current_module_name = 'stock'
        self.admin_mode = False
        self.previous_user_before_admin: Dict[str, Any] | None = None
        self._worker_refs: List[Any] = []

        self.setWindowTitle('VERTIX INTELIGENCE • Michelle Calçados')
        self.resize(1600, 980)
        self.setMinimumSize(1340, 860)

        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.login_widget = LoginWidget(self)
        self.stack.addWidget(self.login_widget)

        self.workspace = QWidget()
        self.stack.addWidget(self.workspace)
        self.nav_buttons: Dict[str, QPushButton] = {}
        self.action_buttons: Dict[str, QPushButton] = {}
        self.pages: Dict[str, BasePage] = {}
        self.page_stack = QStackedWidget()
        self.page_title = QLabel('')
        self.page_title.setObjectName('pageTitle')
        self.page_subtitle = QLabel('')
        self.page_subtitle.setObjectName('pageSubtitle')
        self.action_status_label = QLabel('Painel pronto para uso')
        self.action_status_label.setObjectName('toolbarStatusLabel')
        self.user_badge = QLabel('Sessão offline')
        self.user_badge.setObjectName('softInfoLabel')
        self.clock_date_label = QLabel(format_date_header())
        self.clock_date_label.setObjectName('clockDateLabel')
        self.clock_time_label = QLabel(datetime.now().strftime('%H:%M:%S'))
        self.clock_time_label.setObjectName('clockTimeLabel')
        self.runtime_pill = InfoPill('IA carregando', 'medium')
        self.integration_pill = InfoPill('Integração carregando', 'medium')
        self._busy_actions: set[str] = set()
        self._build_workspace()
        self._configure_theme()
        self._setup_shortcuts()
        self._setup_timers()
        self._schedule_startup_activation()
        self.show_login(reset_session=True)

    # ----- build -----
    def _build_workspace(self) -> None:
        root = QHBoxLayout(self.workspace)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.sidebar_frame = QFrame()
        self.sidebar_frame.setObjectName('sidebar')
        self.sidebar_frame.setFixedWidth(390)
        sidebar_layout = QVBoxLayout(self.sidebar_frame)
        sidebar_layout.setContentsMargins(18, 18, 18, 18)
        sidebar_layout.setSpacing(14)
        brand1 = QLabel('VERTIX INTELIGENCE')
        brand1.setObjectName('heroEyebrow')
        brand2 = QLabel('Michelle Calçados')
        brand2.setObjectName('brandSignature')
        sidebar_layout.addWidget(brand1)
        sidebar_layout.addWidget(brand2)
        sidebar_layout.addSpacing(6)
        sidebar_layout.addWidget(self.user_badge)
        sidebar_layout.addSpacing(6)

        for module_name in ('stock', 'production', 'integration'):
            button = QPushButton(MODULE_META[module_name]['title'])
            button.setProperty('navButton', True)
            button.setCheckable(True)
            button.clicked.connect(lambda _checked=False, name=module_name: self.show_module(name))
            self.nav_buttons[module_name] = button
            sidebar_layout.addWidget(button)

        self.sidebar_context_card = QFrame()
        self.sidebar_context_card.setObjectName('sidebarPanel')
        context_layout = QVBoxLayout(self.sidebar_context_card)
        context_layout.setContentsMargins(16, 16, 16, 16)
        context_layout.setSpacing(12)
        self.sidebar_context_title = QLabel('Painel do setor')
        self.sidebar_context_title.setObjectName('sectionTitle')
        self.sidebar_context_subtitle = QLabel('As ferramentas do setor ativo ficam concentradas neste painel vertical.')
        self.sidebar_context_subtitle.setObjectName('sectionSubtitle')
        self.sidebar_context_subtitle.setWordWrap(True)
        context_layout.addWidget(self.sidebar_context_title)
        context_layout.addWidget(self.sidebar_context_subtitle)
        self.sidebar_tool_holder = QWidget()
        self.sidebar_tool_layout = QVBoxLayout(self.sidebar_tool_holder)
        self.sidebar_tool_layout.setContentsMargins(0, 0, 0, 0)
        self.sidebar_tool_layout.setSpacing(10)
        context_layout.addWidget(self.sidebar_tool_holder)
        self._sidebar_current_widget: QWidget | None = None
        sidebar_layout.addWidget(self.sidebar_context_card, 1)

        logout_button = self._register_action_button('logout', 'Sair', self.logout, 'ghostButton')
        logout_button.setProperty('navButton', True)
        sidebar_layout.addWidget(logout_button)
        root.addWidget(self.sidebar_frame)

        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(22, 22, 22, 22)
        content_layout.setSpacing(18)

        topbar = QFrame()
        topbar.setObjectName('headerCard')
        topbar_layout = QHBoxLayout(topbar)
        topbar_layout.setContentsMargins(22, 18, 22, 18)
        topbar_layout.setSpacing(16)
        titles = QVBoxLayout()
        titles.setSpacing(4)
        titles.addWidget(self.page_title)
        titles.addWidget(self.page_subtitle)
        titles.addWidget(self.action_status_label)
        topbar_layout.addLayout(titles, 1)
        right = QVBoxLayout()
        right.setSpacing(2)
        right.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        right.addWidget(self.clock_date_label, 0, Qt.AlignRight)
        right.addWidget(self.clock_time_label, 0, Qt.AlignRight)
        topbar_layout.addLayout(right)
        content_layout.addWidget(topbar)

        for module_name, page_cls in {
            'stock': StockPage,
            'production': ProductionPage,
            'integration': IntegrationPage,
        }.items():
            page_widget = page_cls(self)
            self.pages[module_name] = page_widget
            wrapper = QScrollArea()
            wrapper.setWidgetResizable(True)
            wrapper.setFrameShape(QFrame.NoFrame)
            wrapper.setObjectName('pageScroll')
            wrapper.setWidget(page_widget)
            self.page_stack.addWidget(wrapper)
        content_layout.addWidget(self.page_stack, 1)
        root.addWidget(content, 1)

    # ----- theme and utility -----
    def _configure_theme(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background: #07101a;
                color: #edf4ff;
                font-family: Arial, "Noto Sans", sans-serif;
                font-size: 13px;
            }
            QMainWindow {
                background: #07101a;
            }
            QFrame#sidebar {
                background: #08131f;
                border-right: 1px solid #15283b;
            }
            QFrame#loginCard, QFrame#headerCard, QFrame#sectionCard, QFrame#heroCard, QFrame#metricCard, QFrame#snapshotCard, QFrame#fieldCard, QFrame#listCard, QFrame#taskCard, QFrame#emptyCard, QFrame#selectionOptionCard, QFrame#selectionSummaryCard, QFrame#sidebarPanel {
                background: #0d1824;
                border: 1px solid #1c3043;
                border-radius: 18px;
            }
            QFrame#heroCard {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #102033,
                    stop:1 #0d1824);
                border-color: #264563;
            }
            QFrame#metricCard[tone="critical"], QFrame#listCard[severity="critical"], QFrame#taskCard[severity="critical"] {
                border-color: #7f3340;
                background: #161821;
            }
            QFrame#metricCard[tone="high"], QFrame#listCard[severity="high"], QFrame#taskCard[severity="high"] {
                border-color: #8b5e1c;
                background: #171710;
            }
            QFrame#metricCard[tone="medium"], QFrame#listCard[severity="medium"], QFrame#taskCard[severity="medium"] {
                border-color: #2f5376;
            }
            QFrame#metricCard[tone="positive"], QFrame#listCard[severity="positive"], QFrame#taskCard[severity="positive"] {
                border-color: #1f6d53;
            }
            QFrame#sizeMiniCard {
                background: #101c2a;
                border: 1px solid #21394f;
                border-radius: 14px;
            }
            QFrame#sizeMiniCard[tone="critical"] {
                border-color: #7f3340;
                background: #161821;
            }
            QFrame#sizeMiniCard[tone="high"] {
                border-color: #8b5e1c;
                background: #171710;
            }
            QFrame#sizeMiniCard[tone="positive"] {
                border-color: #1f6d53;
                background: #0f1b1b;
            }
            QLabel#heroEyebrow {
                color: #86b7ff;
                font-size: 11px;
                font-weight: 800;
                letter-spacing: 1px;
            }
            QLabel#brandSignature {
                color: #f3ccd6;
                font-size: 18px;
                font-weight: 700;
            }
            QLabel#loginTitle, QLabel#pageTitle, QLabel#heroTitle {
                font-size: 28px;
                font-weight: 800;
                color: #ffffff;
            }
            QLabel#heroSubtitle, QLabel#loginSubtitle, QLabel#pageSubtitle, QLabel#sectionSubtitle, QLabel#metricSubtitle, QLabel#listSubtitle, QLabel#fieldHint, QLabel#sizeMiniPairs, QLabel#emptySubtitle {
                color: #98acc4;
            }
            QLabel#sectionTitle {
                font-size: 18px;
                font-weight: 800;
                color: #f8fbff;
            }
            QLabel#metricTitle, QLabel#fieldLabel, QLabel#sizeMiniTitle {
                color: #a8c6e7;
                font-size: 11px;
                font-weight: 800;
                letter-spacing: 0.4px;
                text-transform: uppercase;
            }
            QLabel#selectionOptionTitle {
                color: #f8fbff;
                font-size: 15px;
                font-weight: 800;
            }
            QLabel#selectionOptionSubtitle {
                color: #98acc4;
                font-size: 12px;
            }
            QLabel#metricValue, QLabel#heroValue, QLabel#sizeMiniValue {
                font-size: 30px;
                font-weight: 900;
                color: #ffffff;
            }
            QLabel#sizeMiniValue {
                font-size: 22px;
            }
            QLabel#listTitle, QLabel#emptyTitle, QLabel#inlineLabel {
                color: #edf4ff;
                font-weight: 700;
            }
            QLabel#selectionSummaryLabel {
                color: #8fb0d3;
                font-size: 11px;
                font-weight: 700;
                text-transform: uppercase;
            }
            QLabel#selectionSummaryValue {
                color: #ffffff;
                font-size: 16px;
                font-weight: 800;
            }
            QLabel#clockDateLabel {
                color: #9eb2ca;
                font-size: 11px;
                font-weight: 600;
            }
            QLabel#clockTimeLabel {
                color: #f8fbff;
                font-size: 28px;
                font-weight: 800;
                letter-spacing: 1px;
            }
            QLabel#toolbarStatusLabel {
                color: #89a7c8;
                font-size: 12px;
                font-weight: 600;
            }
            QLabel#softInfoLabel {
                background: #0f1d2d;
                border: 1px solid #223d55;
                border-radius: 12px;
                padding: 10px 12px;
                color: #dceaf7;
            }
            QLabel#pill {
                background: #132130;
                border: 1px solid #29445a;
                border-radius: 11px;
                padding: 6px 10px;
                color: #e5eff9;
                font-size: 11px;
                font-weight: 800;
            }
            QLabel#pill[severity="critical"] {
                background: #2a1821;
                border-color: #8b3950;
                color: #ffdce4;
            }
            QLabel#pill[severity="high"] {
                background: #2b2114;
                border-color: #b7791f;
                color: #ffe8bf;
            }
            QLabel#pill[severity="medium"] {
                background: #142537;
                border-color: #4c8cff;
            }
            QLabel#pill[severity="positive"], QLabel#pill[severity="low"], QLabel#pill[severity="ok"] {
                background: #12261f;
                border-color: #1f8f64;
                color: #d7ffef;
            }
            QFrame#selectionOptionCard {
                background: #0b1520;
                border: 1px solid #24415b;
                border-radius: 16px;
            }
            QFrame#selectionOptionCard[active="true"] {
                border-color: #4c8cff;
                background: #102033;
            }
            QFrame#selectionOptionCard[confirmed="true"] {
                border-color: #1f8f64;
                background: #10211d;
            }
            QFrame#selectionOptionCard:hover {
                border-color: #76a2ff;
                background: #112131;
            }
            QLineEdit, QComboBox, QDateEdit, QSpinBox, QTextEdit, QPlainTextEdit {
                background: #09111b;
                border: 1px solid #223a51;
                border-radius: 12px;
                padding: 10px 12px;
                selection-background-color: #4c8cff;
                selection-color: white;
            }
            QLineEdit:focus, QComboBox:focus, QDateEdit:focus, QSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
                border-color: #4c8cff;
            }
            QComboBox::drop-down {
                border: none;
                width: 28px;
            }
            QPushButton {
                background: #12202f;
                color: #edf4ff;
                border: 1px solid #2a4258;
                border-radius: 12px;
                min-height: 42px;
                padding: 10px 14px;
                font-weight: 700;
                text-align: center;
            }
            QPushButton:hover {
                background: #16283a;
                border-color: #4b6f90;
            }
            QPushButton:checked {
                background: #17304a;
                border-color: #4c8cff;
            }
            QPushButton:disabled {
                background: #0d1722;
                color: #60758d;
                border-color: #1c3043;
            }
            QPushButton[navButton="true"] {
                text-align: left;
                padding-left: 16px;
            }
            QPushButton#primaryButton {
                background: #2e63e9;
                border-color: #76a2ff;
                color: white;
            }
            QPushButton#primaryButton:hover {
                background: #3c72f2;
            }
            QPushButton#dangerButton {
                background: #7b1f2b;
                border-color: #ef6477;
                color: white;
            }
            QPushButton#ghostButton {
                background: transparent;
                border-color: #2a4258;
                color: #d2e4f5;
            }
            QScrollArea#pageScroll {
                border: none;
                background: transparent;
            }
            QTableWidget#dataTable, QTextEdit#chatHistory {
                background: #09111b;
                alternate-background-color: #0d1722;
                border: 1px solid #1f364a;
                border-radius: 14px;
                gridline-color: #162b3d;
            }
            QTableWidget#dataTable::item {
                padding: 8px 10px;
                border-bottom: 1px solid #122536;
            }
            QTableWidget#dataTable::item:selected {
                background: #1d4ed8;
                color: white;
            }
            QHeaderView::section {
                background: #112131;
                color: #dde9f7;
                border: none;
                border-bottom: 1px solid #22384b;
                padding: 10px;
                font-weight: 800;
            }
            QCheckBox {
                spacing: 8px;
            }
            QCheckBox::indicator {
                width: 18px;
                height: 18px;
                border-radius: 6px;
                border: 1px solid #3a526b;
                background: #09111b;
            }
            QCheckBox::indicator:checked {
                background: #2e63e9;
                border-color: #76a2ff;
            }
            QScrollBar:vertical {
                background: #07101a;
                width: 12px;
                margin: 4px;
            }
            QScrollBar::handle:vertical {
                background: #27435b;
                min-height: 36px;
                border-radius: 6px;
            }
            """
        )

    def _setup_shortcuts(self) -> None:
        self._carvalho_shortcuts = []
        for sequence in ('Ctrl+Alt+Shift+Return', 'Meta+Alt+Shift+Return'):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self._on_carvalho_shortcut)
            self._carvalho_shortcuts.append(shortcut)
        self._delete_shortcuts = []
        for sequence in ('Ctrl+Delete', 'Meta+Backspace', 'Meta+Delete'):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.activated.connect(self._handle_admin_delete_shortcut_global)
            self._delete_shortcuts.append(shortcut)

        self._refresh_clock_timer = QTimer(self)
        self._refresh_clock_timer.timeout.connect(self._tick_clock)
        self._refresh_clock_timer.start(1000)

    def _tick_clock(self) -> None:
        now = datetime.now()
        self.clock_date_label.setText(format_date_header(now))
        self.clock_time_label.setText(now.strftime('%H:%M:%S'))

    def _setup_timers(self) -> None:
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self._trigger_background_sync)
        self.ai_timer = QTimer(self)
        self.ai_timer.timeout.connect(self._trigger_ai_cycle)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.setInterval(12000)
        self.refresh_timer.timeout.connect(self.refresh_current_module)
        self.refresh_timer.start()
        self.reschedule_background_sync()
        self.reschedule_ai_cycle()

    def _register_action_button(self, key: str, label: str, slot, object_name: str = 'ghostButton') -> QPushButton:
        button = QPushButton(label)
        button.setObjectName(object_name)
        button.clicked.connect(slot)
        self.action_buttons[key] = button
        return button

    def _set_action_busy(self, key: str, busy: bool, busy_label: str | None = None) -> None:
        button = self.action_buttons.get(key)
        if button is None:
            return
        default_label = {
            'refresh': 'Atualizar módulo',
            'ai': 'Rodar IA',
            'chat': 'iTeligence Michelle',
            'report': 'Relatório',
            'sync': 'Sincronizar agora',
            'logout': 'Sair',
        }.get(key, button.text())
        if busy:
            self._busy_actions.add(key)
            button.setText(busy_label or 'Processando...')
        else:
            self._busy_actions.discard(key)
            button.setText(default_label)
        self._update_action_buttons()

    def _update_action_buttons(self) -> None:
        in_workspace = self.stack.currentWidget() is self.workspace
        page_available = in_workspace and self.current_module_name in self.pages
        for key, button in self.action_buttons.items():
            enabled = True
            if key == 'logout':
                enabled = True
            elif not page_available:
                enabled = False
            elif key in self._busy_actions:
                enabled = False
            elif key == 'refresh' and bool(self._busy_actions.intersection({'ai', 'sync'})):
                enabled = False
            button.setEnabled(enabled)

    def _open_current_page_chat(self) -> None:
        if self.stack.currentWidget() is not self.workspace:
            return
        try:
            self.current_page().open_michelle_chat()
        except Exception as exc:
            self.notify_error('Falha ao abrir o chat', str(exc))

    def _open_current_page_report(self) -> None:
        if self.stack.currentWidget() is not self.workspace:
            return
        try:
            self.current_page().open_report_window()
        except Exception as exc:
            self.notify_error('Falha ao abrir relatório', str(exc))

    def current_page(self) -> BasePage:
        return self.pages.get(self.current_module_name, self.pages['stock'])

    def current_username(self) -> str:
        user = self.current_user or {}
        value = str(user.get('display_name') or user.get('username') or 'Operação').strip()
        normalized = value.lower()
        if 'produção / entrada' in normalized or 'producao / entrada' in normalized or 'módulo produção' in normalized or 'modulo producao' in normalized:
            return 'Setor de Produção'
        legacy_map = {
            'módulo produção / entrada': 'Setor de Produção',
            'módulo produção/entrada': 'Setor de Produção',
            'produção / entrada': 'Setor de Produção',
            'producao / entrada': 'Setor de Produção',
        }
        return legacy_map.get(normalized, value)

    def has_access_to_module(self, module_name: str) -> bool:
        if self.admin_mode:
            return True
        user = self.current_user or {}
        return str(user.get('module') or '') == module_name

    def _refresh_navigation_visibility(self) -> None:
        for name, button in self.nav_buttons.items():
            if name == 'logout':
                continue
            allowed = self.admin_mode or self.has_access_to_module(name)
            button.setVisible(allowed)
            button.setEnabled(allowed)
        logout_button = self.action_buttons.get('logout')
        if logout_button is not None:
            logout_button.setVisible(self.stack.currentWidget() is self.workspace)

    def open_module_for_user(self, user: Dict[str, Any]) -> None:
        self.current_user = dict(user or {})
        self.admin_mode = bool(self.current_user.get('role') == 'admin')
        module_title = MODULE_META.get(str(self.current_user.get('module') or 'stock'), MODULE_META['stock'])['title']
        username = self.current_username()
        self.user_badge.setText(module_title if (username.lower() == module_title.lower() or module_title.lower() in username.lower()) else f"{username} • {module_title}")
        self.stack.setCurrentWidget(self.workspace)
        self._refresh_navigation_visibility()
        self._update_action_buttons()
        self.show_module(str(self.current_user.get('module') or 'stock'))

    def show_login(self, reset_session: bool = False) -> None:
        if reset_session:
            self.current_user = None
            self.current_module_name = 'stock'
            self.admin_mode = False
            self.previous_user_before_admin = None
            self.user_badge.setText('Sessão offline')
        self.stack.setCurrentWidget(self.login_widget)
        self.action_status_label.setText('Aguardando login para liberar o módulo do setor')
        self._mount_sidebar_tool(None, 'Painel do setor', 'As ferramentas do setor ativo ficam concentradas neste painel vertical.')
        self._refresh_navigation_visibility()
        self._update_action_buttons()
        self.login_widget.username_input.setFocus()

    def logout(self) -> None:
        self.show_login(reset_session=True)

    def show_module(self, module_name: str) -> None:
        if module_name not in self.pages:
            return
        if not self.has_access_to_module(module_name):
            self.notify_warning('Acesso restrito', 'Seu login atual não possui acesso a este módulo.')
            return
        self.current_module_name = module_name
        page_index = list(self.pages.keys()).index(module_name)
        self.page_stack.setCurrentIndex(page_index)
        meta = MODULE_META.get(module_name, MODULE_META['stock'])
        self.page_title.setText(meta['title'])
        self.page_subtitle.setText(meta['subtitle'])
        for name, button in self.nav_buttons.items():
            button.setChecked(name == module_name)
        self._refresh_navigation_visibility()
        self._sync_sidebar_with_module(module_name)
        self.action_status_label.setText(f"Setor ativo: {meta['title']} • ações liberadas")
        self._update_action_buttons()
        self.refresh_current_module()

    def refresh_current_module(self) -> None:
        if self.stack.currentWidget() is not self.workspace:
            return
        page = self.current_page()
        page.refresh_data()
        runtime = self.service.get_ai_runtime_status()
        connection = self.service.get_connection_summary()
        self.runtime_pill.set_data(str(runtime.get('label') or runtime.get('mode') or 'IA'), 'positive' if runtime.get('openai_available') else 'medium')
        connected = bool(connection.get('connected'))
        self.integration_pill.set_data(str(connection.get('method_label') or 'UpSeller'), 'positive' if connected else 'high')
        self._update_action_buttons()

    def _mount_sidebar_tool(self, widget: QWidget | None, title: str, subtitle: str) -> None:
        if getattr(self, '_sidebar_current_widget', None) is widget:
            self.sidebar_context_card.setVisible(widget is not None)
            self.sidebar_context_title.setText(title)
            self.sidebar_context_subtitle.setText(subtitle)
            return
        if getattr(self, '_sidebar_current_widget', None) is not None:
            self.sidebar_tool_layout.removeWidget(self._sidebar_current_widget)
            self._sidebar_current_widget.setParent(None)
        self._sidebar_current_widget = widget
        self.sidebar_context_title.setText(title)
        self.sidebar_context_subtitle.setText(subtitle)
        if widget is not None:
            self.sidebar_tool_layout.addWidget(widget)
            self.sidebar_context_card.setVisible(True)
        else:
            self.sidebar_context_card.setVisible(False)

    def _sync_sidebar_with_module(self, module_name: str) -> None:
        page = self.pages.get(module_name)
        widget = None
        title = 'Painel do setor'
        subtitle = 'As ferramentas do setor ativo ficam concentradas neste painel vertical.'
        if page is not None and hasattr(page, 'sidebar_widget'):
            try:
                widget = page.sidebar_widget()
            except Exception:
                widget = None
            if widget is not None:
                title = page.sidebar_title() if hasattr(page, 'sidebar_title') else MODULE_META.get(module_name, MODULE_META['stock'])['title']
                subtitle = 'Seleção operacional concentrada na lateral para agilizar a operação e reduzir ruído visual.'
        self._mount_sidebar_tool(widget, title, subtitle)

    # ----- notifications -----
    def notify_success(self, title: str, message: str) -> None:
        QMessageBox.information(self, title, message)

    def notify_error(self, title: str, message: str) -> None:
        QMessageBox.critical(self, title, message)

    def notify_warning(self, title: str, message: str) -> None:
        QMessageBox.warning(self, title, message)

    # ----- admin mode -----
    def _activate_carvalho_mode(self) -> None:
        if not self.admin_mode:
            self.previous_user_before_admin = dict(self.current_user or {}) if self.current_user else None
        self.admin_mode = True
        self.current_user = {'username': 'carvalho', 'role': 'admin', 'display_name': 'Carvalho', 'module': 'production'}
        self.user_badge.setText('Carvalho • Administração premium')
        self._refresh_navigation_visibility()
        self.show_module('production')

    def disable_carvalho_mode(self) -> None:
        if self.previous_user_before_admin:
            self.open_module_for_user(self.previous_user_before_admin)
            self.previous_user_before_admin = None
            return
        self.show_login(reset_session=True)

    def _on_carvalho_shortcut(self) -> None:
        if self.admin_mode:
            self.disable_carvalho_mode()
            return
        password, ok = QInputDialog.getText(
            self,
            'Modo Administrador Carvalho',
            'Atalho reconhecido. Digite a senha administrativa para liberar o modo Carvalho.',
            QLineEdit.Password,
        )
        if not ok:
            return
        if not self.service.verify_admin_password(password):
            self.notify_error('Acesso negado', 'Senha incorreta para o modo Administrador Carvalho.')
            return
        self._activate_carvalho_mode()
        self.notify_success('Modo Carvalho liberado', 'A área administrativa premium foi habilitada com sucesso.')

    def _handle_admin_delete_shortcut_global(self) -> None:
        if self.stack.currentWidget() is not self.workspace:
            return
        self.current_page().handle_admin_delete_shortcut()

    # ----- background helpers -----
    def run_in_background(self, fn, on_success=None, on_error=None) -> None:
        bridge = WorkerBridge()
        holder = {'thread': None}

        def cleanup(*_args):
            thread = holder.get('thread')
            self._worker_refs = [item for item in self._worker_refs if item[0] is not thread]

        if on_success:
            bridge.finished.connect(on_success)
        if on_error:
            bridge.failed.connect(on_error)
        bridge.finished.connect(cleanup)
        bridge.failed.connect(cleanup)

        def runner():
            try:
                result = fn()
                bridge.finished.emit(result)
            except Exception as exc:
                bridge.failed.emit(str(exc))

        thread = threading.Thread(target=runner, daemon=True)
        holder['thread'] = thread
        self._worker_refs.append((thread, bridge))
        thread.start()

    def reschedule_background_sync(self) -> None:
        config = self.service.get_sync_config()
        interval_seconds = max(5, safe_int(config.get('scan_interval_seconds') or 20))
        self.sync_timer.start(interval_seconds * 1000)

    def reschedule_ai_cycle(self) -> None:
        try:
            raw = self.service.ai.get_config().get('analysis_interval_seconds', 900)
        except Exception:
            raw = 900
        self.ai_timer.start(max(60, safe_int(raw)) * 1000)

    def _trigger_background_sync(self) -> None:
        if self.stack.currentWidget() is not self.workspace or 'sync' in self._busy_actions:
            return
        self.run_in_background(
            lambda: self.service.scan_upseller_now(created_by='auto_sync', force=False),
            self._finish_sync,
            lambda error: self.integration_pill.set_data(f'Falha: {error}', 'high'),
        )

    def run_background_sync_manual(self) -> None:
        if 'sync' in self._busy_actions:
            self.notify_warning('Sincronização em andamento', 'Já existe uma sincronização manual rodando neste momento.')
            return
        self.action_status_label.setText('Sincronização manual em andamento...')
        self._set_action_busy('sync', True, 'Sincronizando...')
        self.run_in_background(
            lambda: self.service.scan_upseller_now(created_by=self.current_username(), force=True),
            self._finish_sync_manual,
            self._handle_sync_manual_error,
        )

    def _finish_sync(self, summary: Any) -> None:
        payload = summary if isinstance(summary, dict) else {}
        severity = 'positive' if safe_int(payload.get('imported_records')) > 0 else 'medium'
        self.integration_pill.set_data(str(payload.get('message') or 'Sincronização concluída'), severity)
        for page in self.pages.values():
            page.on_background_sync(payload)

    def _finish_sync_manual(self, summary: Any) -> None:
        self._set_action_busy('sync', False)
        self._finish_sync(summary)
        payload = summary if isinstance(summary, dict) else {}
        self.action_status_label.setText('Sincronização manual concluída com sucesso')
        self.notify_success('Sincronização concluída', str(payload.get('message') or 'A leitura da integração foi finalizada.'))

    def _handle_sync_manual_error(self, error: str) -> None:
        self._set_action_busy('sync', False)
        self.action_status_label.setText('Falha na sincronização manual')
        self.notify_error('Falha na sincronização', error)

    def _trigger_ai_cycle(self) -> None:
        if self.stack.currentWidget() is not self.workspace or 'ai' in self._busy_actions:
            return
        self.run_in_background(
            lambda: self.service.run_ai_cycle(trigger='timer', send_notifications=True),
            self._finish_ai_cycle,
            lambda error: self.runtime_pill.set_data(f'IA com falha: {error}', 'high'),
        )

    def run_ai_cycle_manual(self) -> None:
        if 'ai' in self._busy_actions:
            self.notify_warning('IA em execução', 'A análise manual da IA já está em andamento.')
            return
        self.action_status_label.setText('IA analisando os dados operacionais...')
        self._set_action_busy('ai', True, 'Executando IA...')
        self.run_in_background(
            lambda: self.service.run_ai_cycle(trigger='manual', send_notifications=True),
            self._finish_ai_cycle_manual,
            self._handle_ai_manual_error,
        )

    def _finish_ai_cycle(self, summary: Any) -> None:
        payload = summary if isinstance(summary, dict) else {}
        status = self.service.get_ai_runtime_status()
        self.runtime_pill.set_data(str(status.get('label') or 'IA'), 'positive' if payload.get('status') == 'ok' else 'medium')
        for page in self.pages.values():
            page.on_ai_cycle(payload)

    def _finish_ai_cycle_manual(self, summary: Any) -> None:
        self._set_action_busy('ai', False)
        self._finish_ai_cycle(summary)
        payload = summary if isinstance(summary, dict) else {}
        message = str(payload.get('message') or payload.get('summary') or 'A IA concluiu a leitura operacional.')
        self.action_status_label.setText('IA concluída e painel atualizado')
        self.notify_success('IA executada', message)

    def _handle_ai_manual_error(self, error: str) -> None:
        self._set_action_busy('ai', False)
        self.action_status_label.setText('Falha na execução manual da IA')
        self.notify_error('Falha na IA', error)

    def _schedule_startup_activation(self) -> None:
        QTimer.singleShot(2800, self._trigger_startup_activation)

    def _trigger_startup_activation(self) -> None:
        self.run_in_background(
            lambda: self.service.send_startup_activation(reason='app_start', warmup=True),
            lambda _result: None,
            lambda _error: None,
        )
