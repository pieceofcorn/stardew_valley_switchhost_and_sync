from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


def styles():
    dark = QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    palette = {
        "canvas": "#1D221E", "paper": "#262D27", "line": "#39443A", "ink": "#EBF0E8",
        "muted": "#AFBCAF", "quiet": "#252F27", "accent": "#80BC8B", "green": "#326243",
        "mint": "#2D4031", "amber": "#F2B57B", "sand": "#493622", "blue": "#A6C6FF",
        "sky": "#293A55", "red": "#FFA9A3", "rose": "#48302F",
    } if dark else {
        "canvas": "#F7F6F2", "paper": "#FFFFFF", "line": "#E6E4DD", "ink": "#253327",
        "muted": "#626D62", "quiet": "#EEEEE8", "accent": "#3D7546", "green": "#4E8D57",
        "mint": "#E7F1E5", "amber": "#A44C13", "sand": "#FAEBDC", "blue": "#235EA9",
        "sky": "#E7EFFB", "red": "#AD3333", "rose": "#F9E8E6",
    }
    sheet = """
QWidget { color: @ink; font-family: 'Microsoft YaHei UI'; font-size: 12px; }
QDialog, QMessageBox, QFileDialog { background: @canvas; }
QFrame#shell { background: @canvas; border: 1px solid @line; border-radius: 13px; }
QFrame#titlebar { background: @paper; border-top-left-radius: 13px; border-top-right-radius: 13px; }
QFrame#sidebar { background: @paper; border-bottom-left-radius: 13px; border-right: 1px solid @line; }
QFrame[card='true'] { background: @paper; border: 1px solid @line; border-radius: 12px; }
QFrame#actionPanel { background: @quiet; border: 1px solid @line; border-radius: 12px; }
QFrame#rule { background: @line; }
QLabel#title { font-size: 13px; font-weight: 700; }
QLabel#heading { font-size: 28px; font-weight: 700; }
QLabel#farm { font-size: 23px; font-weight: 700; }
QLabel#section { font-size: 15px; font-weight: 700; }
QLabel#muted, QLabel#logText { color: @muted; }
QLabel#mono, QLabel#logText, QPlainTextEdit { font-family: 'Cascadia Code', 'Consolas', 'Microsoft YaHei UI'; }
QPushButton, QComboBox, QSpinBox, QLineEdit {
    background: @paper; border: 1px solid @line; border-radius: 7px; padding: 6px 10px;
    min-height: 19px;
}
QPushButton:hover, QComboBox:hover, QSpinBox:hover, QLineEdit:hover { border-color: @accent; }
QPushButton:focus, QComboBox:focus, QSpinBox:focus, QLineEdit:focus, QListWidget:focus {
    border-color: @accent;
}
QPushButton:disabled { background: @quiet; color: @muted; border-color: @line; }
QPushButton#primary { background: @green; color: #FFFFFF; border-radius: 9px; font-weight: 700; }
QPushButton#primary:hover { background: @accent; color: @paper; }
QPushButton#primary:disabled { background: @mint; color: @muted; }
QPushButton#smart { background: @green; color: white; border-radius: 11px; font-size: 16px; font-weight: 700; }
QPushButton#smart:hover { background: @accent; color: @paper; }
QPushButton#smart:disabled { background: @mint; color: @muted; }
QPushButton[tone='green'], QLabel[tone='green'] { background: @mint; color: @accent; }
QPushButton[tone='amber'], QLabel[tone='amber'] { background: @sand; color: @amber; }
QPushButton[tone='blue'], QLabel[tone='blue'] { background: @sky; color: @blue; }
QPushButton[tone='red'], QLabel[tone='red'] { background: @rose; color: @red; }
QPushButton[tone='muted'], QLabel[tone='muted'] { background: @quiet; color: @muted; }
QPushButton[tone]:disabled { opacity: 0.7; color: @muted; }
QPushButton[badge='true'] { padding: 3px 9px; border: 1px solid transparent; border-radius: 13px; }
QPushButton[badge='true']:hover { border-color: @line; }
QLabel[pill='true'] { padding: 4px 7px; border-radius: 5px; font-size: 11px; }
QPushButton#nav { border: 0; text-align: center; padding: 7px 0; color: @muted; }
QPushButton#nav:checked { background: @mint; color: @accent; font-weight: 700; }
QPushButton#nav:hover, QPushButton#flat:hover { background: @quiet; }
QPushButton#flat { border: 0; background: transparent; padding: 4px 8px; }
QPushButton#close { border: 0; background: transparent; padding: 4px 8px; }
QPushButton#close:hover { color: @red; background: @rose; }
QComboBox::drop-down { border: 0; width: 21px; }
QComboBox QAbstractItemView { background: @paper; selection-background-color: @mint; selection-color: @ink; }
QListWidget, QPlainTextEdit { background: @paper; border: 1px solid @line; border-radius: 7px; outline: 0; }
QListWidget::item { min-height: 38px; padding: 6px 9px; border-bottom: 1px solid @line; }
QListWidget::item:selected { background: @mint; color: @ink; }
QListWidget::item:hover:!selected { background: @quiet; }
QTabWidget::pane { border: 1px solid @line; border-radius: 9px; background: @paper; }
QTabBar::tab { background: @quiet; color: @muted; padding: 7px 16px; margin-right: 3px;
    border-top-left-radius: 7px; border-top-right-radius: 7px; }
QTabBar::tab:selected { background: @mint; color: @accent; font-weight: 700; }
QProgressBar { background: @quiet; border: 0; border-radius: 4px; text-align: center; }
QProgressBar::chunk { background: @green; border-radius: 4px; }
QScrollArea, QWidget#scrollBody, QWidget#historyTab { background: transparent; border: 0; }
QScrollBar:vertical { background: transparent; width: 8px; }
QScrollBar::handle:vertical { background: @line; border-radius: 4px; min-height: 20px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QToolTip { background: @ink; color: @paper; padding: 4px; }
"""
    for name, value in palette.items():
        sheet = sheet.replace(f"@{name}", value)
    return sheet
