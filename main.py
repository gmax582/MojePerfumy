"""Punkt startowy aplikacji MojePerfumy."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from src.database import PerfumeDatabase  # noqa: E402
from src.logging_config import get_logger, setup_logging  # noqa: E402
from src.models import UserProfile  # noqa: E402
from src.ui.main_window import MainWindow  # noqa: E402
from src.ui.profile_dialogs import ProfilePickerDialog  # noqa: E402
from src.ui.theme import build_stylesheet, get_palette  # noqa: E402


def _select_startup_profile(db: PerfumeDatabase, app: QApplication) -> UserProfile | None:
    """Rozstrzyga profil startowy (auto-logowanie bez PIN-u albo ekran wyboru profilu)."""
    last_profile = db.get_last_or_default_profile()
    if db.get_setting("auto_login", "0") == "1" and not last_profile.has_pin:
        return last_profile

    palette = get_palette(last_profile.theme)
    app.setStyleSheet(build_stylesheet(palette))

    dlg = ProfilePickerDialog(db, mode="startup", palette=palette)
    if dlg.exec() == QDialog.DialogCode.Accepted and dlg.selected_profile is not None:
        return dlg.selected_profile
    return None


def _install_excepthook() -> None:
    """Loguje nieobsłużone wyjątki aplikacji do pliku diagnostycznego przed przekazaniem dalej."""
    prev_hook = sys.excepthook
    log = get_logger("main")

    def _hook(exc_type: type[BaseException], exc_value: BaseException, exc_tb: object) -> None:
        if not issubclass(exc_type, KeyboardInterrupt):
            log.critical("Nieobsłużony wyjątek aplikacji", exc_info=(exc_type, exc_value, exc_tb))  # type: ignore[arg-type]
        prev_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook


def main() -> int:
    setup_logging()
    _install_excepthook()
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("MojePerfumy")
    app.setOrganizationName("MojePerfumy")
    app.setFont(QFont("Segoe UI", 10))

    db = PerfumeDatabase()
    try:
        selected = _select_startup_profile(db, app)
        if selected is None or selected.id is None:
            return 0

        db.set_active_profile(int(selected.id))
        window = MainWindow(db=db)
        window.show()
        return app.exec()
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
