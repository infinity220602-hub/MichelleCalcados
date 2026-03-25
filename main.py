from __future__ import annotations

import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from ui import InventoryApp


def build_application() -> QApplication:
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName('VERTIX INTELIGENCE')
    app.setOrganizationName('Michelle Calcados')
    app.setStyle('Fusion')
    return app


if __name__ == '__main__':
    app = build_application()
    window = InventoryApp()
    window.show()
    sys.exit(app.exec())
