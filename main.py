import site
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    local_deps = Path(__file__).resolve().with_name(".build-deps")
    if local_deps.is_dir():
        site.addsitedir(str(local_deps))

from PySide6.QtCore import QLockFile
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from theme import styles
from ui import MainWindow


def main():
    frozen = getattr(sys, "frozen", False)
    root = Path(sys.executable if frozen else __file__).resolve().parent
    assets = Path(sys._MEIPASS) if frozen else root
    app = QApplication(sys.argv)
    app.setApplicationName("星露谷存档同步")
    app.setDesktopFileName("StardewSaveSync")
    icon = QIcon(str(assets / "stardew-sync.ico"))
    if icon.isNull():
        icon = QIcon(str(assets / "stardew-sync.png"))
    app.setWindowIcon(icon)
    app.setStyleSheet(styles())
    app.styleHints().colorSchemeChanged.connect(lambda _: app.setStyleSheet(styles()))
    lock = QLockFile(str(root / "instance.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, "星露谷存档同步", "程序已打开，或程序所在目录不可写。")
        return 1
    try:
        window = MainWindow(root, icon)
    except (OSError, ValueError) as error:
        QMessageBox.critical(None, "启动失败", f"无法读取程序设置。\n{error}")
        return 1
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
