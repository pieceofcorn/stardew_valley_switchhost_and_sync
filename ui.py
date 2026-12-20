import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import partial
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
                               QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSizeGrip, QSizePolicy,
                               QSpinBox, QStackedWidget, QSystemTrayIcon, QTabWidget, QVBoxLayout, QWidget)

from saves import default_saves, paths
from sync import Review, Service
from transport import AppError, AuthenticationError, NetworkError, RemoteChanged, git_executable, install_mingit
from windows import game_running, shortcut


LEFT = Qt.AlignmentFlag.AlignLeft
CENTER = Qt.AlignmentFlag.AlignCenter
USER = Qt.ItemDataRole.UserRole
PAGE_NAMES = ("一键同步", "存档管理", "历史版本", "设置与向导")
STATUS = {"equal": "已同步", "upload": "本地领先", "download": "云端领先", "conflict": "进度冲突",
          "local_only": "仅本机进度",
          "missing": "暂无存档"}


def label(text="", role=""):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    if role:
        widget.setObjectName(role)
    return widget


def wrapped(text, role="muted"):
    widget = label(text, role)
    widget.setWordWrap(True)
    return widget


def button(text, clicked=None, *, role="", tone=""):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if role:
        widget.setObjectName(role)
    if tone:
        widget.setProperty("tone", tone)
    if clicked:
        widget.clicked.connect(clicked)
    return widget


def set_tone(widget, tone):
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        widget.style().unpolish(widget)
        widget.style().polish(widget)


def bar(*widgets, spacing=8):
    layout = QHBoxLayout()
    layout.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            layout.addStretch()
        else:
            layout.addWidget(widget)
    return layout


def card(parent=None, heading=""):
    panel = QFrame(parent)
    panel.setProperty("card", True)
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(8)
    if heading:
        layout.addWidget(label(heading, "section"))
    return panel, layout


def time_display(date, *, short=False):
    try:
        local = datetime.fromisoformat(date).astimezone()
    except (ValueError, TypeError):
        return "—"
    return local.strftime("%m-%d %H:%M" if short else "%Y-%m-%d %H:%M:%S")


def relative_time(date):
    try:
        date = datetime.fromisoformat(date).astimezone()
    except (ValueError, TypeError):
        return "时间未知"
    minutes = max(0, int((datetime.now().astimezone() - date).total_seconds()) // 60)
    if minutes < 1:
        return "刚刚"
    if minutes < 60:
        return f"{minutes} 分钟前"
    if minutes < 1440:
        return f"{minutes // 60} 小时前"
    return f"{minutes // 1440} 天前"


def size_label(size):
    return f"{size / (1024 ** 2):.1f} MB" if size >= 1024 ** 2 else f"{size / 1024:.1f} KB"


def confirm(parent, title, text, action):
    alert = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=parent)
    proceed = alert.addButton(action, QMessageBox.ButtonRole.AcceptRole)
    cancel = alert.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    alert.setDefaultButton(cancel)
    alert.exec()
    return alert.clickedButton() == proceed


class Bridge(QObject):
    log = Signal(str)
    finished = Signal(object, object, object, bool)


class TitleBar(QFrame):
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().windowHandle().startSystemMove()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.window().toggle_maximize()


class MainWindow(QWidget):
    def __init__(self, root, icon, *, auto_start=True):
        super().__init__(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle("星露谷存档同步")
        self.setWindowIcon(icon)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(860, 580)
        self.setMinimumSize(760, 520)
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.center() - self.rect().center())
        self.bridge = Bridge(self)
        self.bridge.log.connect(self.log_message)
        self.bridge.finished.connect(self.finish_task)
        self.service = Service(root, self.bridge.log.emit)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stardew-sync")
        self.busy = False
        self.pending = None
        self.pending_since = 0.0
        self.game_active = None
        self.cloud_ready = False
        self.network_failed = False
        self.permission = ""
        self.worlds, self.cloud, self.head = {}, {}, ""
        self.catalog_errors = []
        self.history_head = ""
        self.selected = self.service.settings["world"]
        self.navigation = []
        self.git_checked = False
        self.wizard = None
        self.setup_shell(icon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("星露谷存档同步")
        if auto_start and self.tray.isSystemTrayAvailable():
            self.tray.show()
        self.process_timer = QTimer(self)
        self.process_timer.timeout.connect(self.poll_game)
        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.background_refresh)
        self.refresh_view()
        if auto_start:
            self.process_timer.start(1500)
            self.refresh_timer.start(60000)
            QTimer.singleShot(0, self.startup)

    def setup_shell(self, icon):
        frame = QFrame(objectName="shell")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(frame)
        vertical = QVBoxLayout(frame)
        vertical.setContentsMargins(1, 1, 1, 1)
        vertical.setSpacing(0)
        title = TitleBar(objectName="titlebar")
        title.setFixedHeight(42)
        image = label()
        image.setPixmap(icon.pixmap(QSize(27, 27)))
        header = bar(image, label("星露谷存档同步", "title"), None,
                     button("−", self.showMinimized, role="flat"), button("□", self.toggle_maximize, role="flat"),
                     button("×", self.close, role="close"), spacing=5)
        header.setContentsMargins(12, 0, 5, 0)
        title.setLayout(header)
        vertical.addWidget(title)
        line = QFrame(objectName="rule")
        line.setFixedHeight(1)
        vertical.addWidget(line)
        body = QHBoxLayout()
        body.setSpacing(0)
        vertical.addLayout(body, 1)
        self.sidebar = QFrame(objectName="sidebar")
        self.sidebar.setFixedWidth(72)
        nav = QVBoxLayout(self.sidebar)
        nav.setContentsMargins(7, 10, 7, 10)
        nav.setSpacing(7)
        self.nav_toggle = button("☰", self.toggle_navigation, role="flat")
        self.nav_toggle.setToolTip("展开或收起导航")
        nav.addWidget(self.nav_toggle)
        self.pages = QStackedWidget()
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        icons = ("⇄", "▤", "◷", "⚙")
        for index, (name, glyph, short) in enumerate(zip(PAGE_NAMES, icons, ("同步", "存档", "历史", "设置"))):
            entry = button(f"{glyph}\n{short}", partial(self.navigate, index), role="nav")
            entry.setCheckable(True)
            entry.setFixedHeight(53)
            entry.setToolTip(name)
            self.nav_group.addButton(entry, index)
            self.navigation.append((entry, name, glyph, short))
            nav.addWidget(entry)
        self.nav_group.button(0).setChecked(True)
        nav.addStretch()
        body.addWidget(self.sidebar)
        body.addWidget(self.pages, 1)
        for page in (self.setup_dashboard(), self.setup_worlds(), self.setup_history(), self.setup_settings()):
            self.pages.addWidget(page)
        grip = QSizeGrip(self)
        grip.setFixedSize(12, 12)
        self.grip = grip

    def resizeEvent(self, event):
        if hasattr(self, "grip"):
            self.grip.move(self.width() - 14, self.height() - 14)
            self.grip.raise_()
        if hasattr(self, "footer"):
            self.size_dashboard()
        super().resizeEvent(event)

    def toggle_navigation(self):
        expanded = self.sidebar.width() == 72
        self.sidebar.setFixedWidth(160 if expanded else 72)
        for entry, name, glyph, short in self.navigation:
            entry.setText(f"{glyph}    {name}" if expanded else f"{glyph}\n{short}")

    def toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def page(self, title, *actions):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 14, 22, 13)
        layout.setSpacing(10)
        layout.addLayout(bar(label(title, "heading"), None, *actions))
        return page, layout

    def picker(self):
        choice = QComboBox()
        choice.setMinimumWidth(130)
        choice.currentIndexChanged.connect(lambda _: self.select_world(choice.currentData()))
        return choice

    def setup_dashboard(self):
        self.dashboard_refresh = button("↻  刷新状态", self.refresh)
        page, layout = self.page(PAGE_NAMES[0], self.dashboard_refresh)
        self.game_badge = button("● 检测游戏状态")
        self.game_badge.setToolTip("游戏运行中时，上传等待游戏退出，下载暂时禁用。")
        self.network_badge = button("● GitHub 待检测", self.repair_network)
        self.remote_badge = button("● 配置仓库", self.show_wizard)
        for badge in (self.game_badge, self.network_badge, self.remote_badge):
            badge.setProperty("badge", True)
            set_tone(badge, "muted")
        layout.addLayout(bar(self.game_badge, self.network_badge, self.remote_badge, None, spacing=6))

        world, details = card()
        world.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        columns = QHBoxLayout()
        columns.setSpacing(15)
        details.addLayout(columns)
        left = QVBoxLayout()
        left.setSpacing(5)
        self.farm = label("未找到存档", "farm")
        self.farm.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.farm_info = wrapped("请确认游戏已创建角色，或在设置中选择 Saves 目录。")
        self.world_picker = self.picker()
        self.world_picker.setMaximumWidth(255)
        left.addWidget(self.farm)
        left.addWidget(self.farm_info)
        left.addWidget(self.world_picker)
        columns.addLayout(left, 3)
        separator = QFrame(objectName="rule")
        separator.setFixedWidth(1)
        columns.addWidget(separator)
        comparison = QVBoxLayout()
        comparison.setSpacing(7)
        self.local_time, self.cloud_time = label("—", "mono"), label("—", "mono")
        self.local_status, self.cloud_status = label(), label()
        for status in (self.local_status, self.cloud_status):
            status.setProperty("pill", True)
        comparison.addLayout(bar(label("本地存档", "muted"), None, self.local_status))
        comparison.addWidget(self.local_time)
        comparison.addLayout(bar(label("GitHub 云端", "muted"), None, self.cloud_status))
        comparison.addWidget(self.cloud_time)
        columns.addLayout(comparison, 2)
        layout.addWidget(world)

        action = QFrame(objectName="actionPanel")
        actions = QVBoxLayout(action)
        actions.setContentsMargins(13, 10, 13, 10)
        actions.setSpacing(7)
        actions.addStretch(1)
        self.smart = button("⇄   一键智能同步", partial(self.request_sync, "smart"), role="smart")
        self.smart.setFixedSize(400, 70)
        actions.addWidget(self.smart, alignment=CENTER)
        self.smart_hint = wrapped("配置仓库后开始同步。")
        self.smart_hint.setAlignment(CENTER)
        actions.addWidget(self.smart_hint)
        self.upload = button("↑  一键上传", partial(self.request_sync, "upload"), tone="amber")
        self.download = button("↓  一键下载", partial(self.request_sync, "download"), tone="blue")
        for action_button in (self.upload, self.download):
            action_button.setFixedHeight(34)
        secondary = QWidget()
        secondary.setFixedWidth(400)
        secondary.setLayout(bar(self.upload, self.download))
        actions.addWidget(secondary, alignment=CENTER)
        self.cancel_wait = button("取消等待", self.cancel_pending)
        self.cancel_wait.hide()
        actions.addWidget(self.cancel_wait, alignment=CENTER)
        self.step = QProgressBar()
        self.step.setRange(0, 4)
        self.step.setTextVisible(False)
        self.step.setFixedSize(250, 4)
        self.step.hide()
        actions.addWidget(self.step, alignment=CENTER)
        actions.addStretch(1)
        layout.addWidget(action, 1)

        footer, footer_layout = card()
        self.footer = footer
        footer.setFixedHeight(35)
        footer_layout.setContentsMargins(8, 2, 8, 2)
        footer_layout.setSpacing(3)
        self.log_toggle = button("展开日志  ▾", self.toggle_log, role="flat")
        self.latest_log = label("准备就绪", "logText")
        self.latest_log.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer_layout.addLayout(bar(self.latest_log, self.log_toggle))
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(400)
        self.log.setFixedHeight(99)
        self.log.hide()
        footer_layout.addWidget(self.log)
        layout.addWidget(footer)
        return page

    def setup_worlds(self):
        self.world_refresh = button("↻  刷新状态", self.refresh)
        page, layout = self.page(PAGE_NAMES[1], self.world_refresh, button("打开存档文件夹", self.open_saves))
        self.world_paths = wrapped("", "mono")
        layout.addWidget(self.world_paths)
        columns = QHBoxLayout()
        columns.setSpacing(10)
        for side, caption, action, direction, tone in (("local", "本地游戏存档", "↑  仅上传此档", "upload", "amber"),
                                                       ("cloud", "GitHub 云端存档", "↓  仅下载此档", "download", "blue")):
            panel, content = card(heading=caption)
            listing = QListWidget()
            listing.setWordWrap(True)
            listing.currentItemChanged.connect(lambda *_: self.update_controls())
            listing.itemDoubleClicked.connect(lambda item: self.select_world(item.data(USER)))
            setattr(self, side + "_list", listing)
            content.addWidget(listing, 1)
            execute = button(action, partial(self.sync_list_selection, listing, direction), tone=tone)
            setattr(self, side + "_action", execute)
            content.addLayout(bar(None, execute))
            columns.addWidget(panel, 1)
        layout.addLayout(columns, 1)
        self.catalog_note = wrapped("")
        layout.addWidget(self.catalog_note)
        return page

    def setup_history(self):
        self.history_picker = self.picker()
        page, layout = self.page(PAGE_NAMES[2], self.history_picker)
        self.history_tabs = QTabWidget()
        cloud_tab = QWidget(objectName="historyTab")
        cloud_layout = QVBoxLayout(cloud_tab)
        self.cloud_history = QListWidget()
        self.cloud_history.setWordWrap(True)
        self.cloud_history.currentItemChanged.connect(lambda *_: self.update_controls())
        self.history_reload = button("↻  刷新历史", self.load_history)
        self.cloud_restore = button("回退到此版本", self.confirm_cloud_restore, tone="red")
        self.history_note = wrapped("选择世界以查看提交历史。")
        cloud_layout.addLayout(bar(self.history_note, None, self.history_reload))
        cloud_layout.addWidget(self.cloud_history, 1)
        cloud_layout.addLayout(bar(None, self.cloud_restore))
        self.history_tabs.addTab(cloud_tab, "GitHub 云端历史")
        snapshot_tab = QWidget(objectName="historyTab")
        snapshot_layout = QVBoxLayout(snapshot_tab)
        self.quota = label("", "muted")
        self.quota_bar = QProgressBar()
        self.quota_bar.setTextVisible(False)
        self.quota_bar.setFixedHeight(6)
        self.snapshots = QListWidget()
        self.snapshots.setWordWrap(True)
        self.snapshots.currentItemChanged.connect(lambda *_: self.update_controls())
        self.restore_snapshot = button("恢复此快照", self.confirm_snapshot_restore, tone="blue")
        self.delete_snapshot = button("删除此快照", partial(self.confirm_delete, False), tone="red")
        self.clear_snapshots = button("清理全部快照", partial(self.confirm_delete, True), tone="red")
        snapshot_layout.addLayout(bar(self.quota, None, button("修改上限", partial(self.navigate, 3)),
                                      self.clear_snapshots))
        snapshot_layout.addWidget(self.quota_bar)
        snapshot_layout.addWidget(self.snapshots, 1)
        snapshot_layout.addLayout(bar(None, self.delete_snapshot, self.restore_snapshot))
        self.history_tabs.addTab(snapshot_tab, "本地快照")
        self.history_tabs.currentChanged.connect(self.history_tab_changed)
        layout.addWidget(self.history_tabs, 1)
        return page

    def setup_settings(self):
        page, layout = self.page(PAGE_NAMES[3])
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget(objectName="scrollBody")
        settings = QVBoxLayout(content)
        settings.setContentsMargins(0, 0, 5, 0)
        settings.setSpacing(8)

        repository, repo_layout = card(heading="GitHub 仓库")
        self.repo_details = wrapped("尚未绑定仓库。", "mono")
        self.wizard_button = button("启动配置向导", self.show_wizard, role="primary")
        repo_layout.addWidget(self.repo_details)
        self.git_details = wrapped("首次启动将检查本机 Git。", "muted")
        repo_layout.addWidget(self.git_details)
        self.git_button = button("重新检测 Git", self.ensure_git)
        repo_layout.addLayout(bar(self.git_button, None, self.wizard_button))
        settings.addWidget(repository)

        directories, directory_layout = card(heading="存档目录与桌面")
        form = QFormLayout()
        self.saves_path = wrapped("", "mono")
        self.repo_path = wrapped("", "mono")
        form.addRow("游戏 Saves", self.saves_path)
        form.addRow("独立 Git 仓库", self.repo_path)
        directory_layout.addLayout(form)
        self.default_path_button = button("自动检测 Saves", self.choose_default)
        self.game_path_button = button("选择 Saves", self.choose_game_path)
        self.repo_path_button = button("更改仓库位置", self.choose_repo_path)
        self.shortcut_button = button("创建桌面快捷方式", self.make_shortcut)
        directory_layout.addLayout(bar(self.default_path_button, self.game_path_button, self.repo_path_button, None))
        directory_layout.addLayout(bar(self.shortcut_button, None))
        settings.addWidget(directories)

        network, network_layout = card(heading="网络代理")
        self.proxy_mode = QComboBox()
        for text, mode in (("自动检测本地代理端口", "auto"), ("手动指定端口", "manual"), ("直连", "direct")):
            self.proxy_mode.addItem(text, mode)
        self.proxy_port = QSpinBox()
        self.proxy_port.setRange(1, 65535)
        self.proxy_port.setPrefix("端口 ")
        self.proxy_port.setKeyboardTracking(False)
        self.proxy_test = button("测试 GitHub 连通性", self.test_network)
        self.reconnect = QCheckBox("连接失败时重新检测并重试一次")
        network_layout.addLayout(bar(self.proxy_mode, self.proxy_port, None, self.proxy_test))
        network_layout.addWidget(self.reconnect)
        settings.addWidget(network)

        protection, protection_layout = card(heading="快照与游戏保护")
        self.limit = QSpinBox()
        self.limit.setRange(1, 100)
        self.limit.setKeyboardTracking(False)
        self.limit.setSuffix(" 份")
        self.guard = QCheckBox("游戏运行时禁用覆盖，上传等待退出")
        self.host_switch = QCheckBox("下载到本机时自动切换为本机房主")
        self.host_switch.setToolTip("仅在本机已有相同农场的角色时，按角色 ID 匹配云端。进游戏时使用 SMAPI 和 HostSwitcher 2.0.0。")
        protection_layout.addLayout(bar(label("每个世界的快照上限"), self.limit, None))
        protection_layout.addWidget(wrapped("创建快照后，自动清理该世界最早的超额快照。"))
        protection_layout.addWidget(self.guard)
        protection_layout.addWidget(self.host_switch)
        settings.addWidget(protection)
        settings.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        preferences = self.service.settings
        self.proxy_mode.setCurrentIndex(self.proxy_mode.findData(preferences["proxy_mode"]))
        self.proxy_port.setValue(preferences["proxy_port"])
        self.reconnect.setChecked(preferences["reconnect"])
        self.limit.setValue(preferences["limit"])
        self.guard.setChecked(preferences["guard"])
        self.host_switch.setChecked(preferences["host_switch"])
        self.proxy_mode.currentIndexChanged.connect(lambda _: self.save_network_preferences())
        self.proxy_port.valueChanged.connect(lambda _: self.save_network_preferences())
        self.reconnect.toggled.connect(lambda _: self.save_network_preferences())
        self.limit.valueChanged.connect(lambda amount: self.save_preference(limit=amount))
        self.guard.toggled.connect(lambda value: self.save_preference(guard=value))
        self.host_switch.toggled.connect(self.set_host_switch)
        return page

    @Slot(str)
    def log_message(self, message):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.appendPlainText(f"{stamp}  {message}")
        self.latest_log.setText(f"{stamp}  {message.splitlines()[0]}")
        self.latest_log.setToolTip(message)
        if self.busy and len(message) > 4 and message[:3] in {"1/4", "2/4", "3/4", "4/4"}:
            self.step.show()
            self.step.setValue(int(message[0]))
            self.smart_hint.setText(message)

    def toggle_log(self):
        opening = self.log.isHidden()
        self.log.setVisible(opening)
        self.log_toggle.setText("收起日志  ▴" if opening else "展开日志  ▾")
        self.size_dashboard()

    def size_dashboard(self):
        small = self.height() < 550
        opening = not self.log.isHidden()
        self.smart.setFixedHeight(55 if small or opening else 70)
        self.log.setFixedHeight(74 if small else 99)
        self.footer.setFixedHeight((110 if small else 134) if opening else 35)

    def startup(self):
        self.poll_game()
        self.submit("正在检查 Git 与本地存档", lambda: (git_executable(self.service.root), self.service.catalog(False)),
                    self.startup_done, interactive=False)

    def startup_done(self, data):
        executable, catalog = data
        self.set_git(executable)
        self.set_catalog(catalog, cloud_ready=False)
        if executable and self.service.settings["remote"]:
            self.refresh(quiet=True)
        elif not executable:
            self.offer_mingit()

    def set_git(self, executable):
        self.git_checked = True
        self.service.git = executable
        if executable:
            portable = executable.is_relative_to(self.service.root / "MinGit")
            self.log_message(f"使用{'便携 MinGit' if portable else '本机 Git'} · {executable}")
        else:
            self.log_message("未找到可用的 Git")
        self.refresh_view()

    def ensure_git(self):
        self.submit("正在检测 Git", lambda: git_executable(self.service.root), self.ensure_git_done)

    def ensure_git_done(self, executable):
        self.set_git(executable)
        if not executable:
            self.offer_mingit()

    def offer_mingit(self):
        prompt = QMessageBox(QMessageBox.Icon.Information, "未检测到 Git",
                             "可以从 Git for Windows 下载便携 MinGit 到程序目录。你也可以安装系统 Git 后重新检测。",
                             parent=self)
        proceed = prompt.addButton("下载 MinGit", QMessageBox.ButtonRole.AcceptRole)
        later = prompt.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(later)
        prompt.exec()
        if prompt.clickedButton() == proceed:
            self.submit("准备下载 MinGit", lambda: install_mingit(self.service.root, self.service.network),
                        self.set_git)

    def submit(self, message, operation, callback, *, interactive=True):
        if self.busy:
            return
        self.busy = True
        self.log_message(message)
        self.update_controls()

        def task():
            try:
                result = operation()
            except Exception as error:
                self.bridge.finished.emit(operation, callback, error, interactive)
            else:
                self.bridge.finished.emit(operation, callback, result, interactive)

        self.executor.submit(task)

    @Slot(object, object, object, bool)
    def finish_task(self, operation, callback, result, interactive):
        self.busy = False
        if isinstance(result, Exception):
            self.handle_error(result, operation, callback, interactive)
        else:
            if self.service.network.proxy is not None:
                self.network_failed = False
            try:
                callback(result)
            except (AppError, OSError, ValueError) as error:
                self.handle_error(error, operation, callback, interactive)
        self.refresh_view()

    def handle_error(self, error, operation, callback, interactive):
        message = str(error)
        if isinstance(error, OSError) and not isinstance(error, subprocess.CalledProcessError):
            message = f"无法读写文件。请检查磁盘空间、目录权限或文件占用。\n{message}"
        self.log_message(message or type(error).__name__)
        if isinstance(error, NetworkError):
            self.network_failed = True
            self.cloud_ready = False
        if isinstance(error, AuthenticationError):
            self.permission = "凭证需要重新验证"
            self.cloud_ready = False
        if not interactive:
            return
        if isinstance(error, NetworkError):
            self.repair_network(operation=operation, callback=callback)
            return
        if isinstance(error, AuthenticationError) and self.wizard is None:
            if confirm(self, "GitHub 凭证需要检查", message, "打开配置向导"):
                self.show_wizard()
            return
        QMessageBox.warning(self.wizard or self, "操作未完成", message)

    def poll_game(self):
        try:
            was_active = self.game_active
            self.game_active = game_running()
        except OSError as error:
            if self.game_active is not None:
                self.log_message(f"游戏进程状态不可用 · {error}")
            self.game_active = None
            self.refresh_view()
            return
        if self.game_active != was_active:
            self.refresh_view()
        if (not self.busy and self.pending and self.game_active is False and not QApplication.activeModalWidget() and
                time.monotonic() >= self.pending_since):
            world, direction, decision = self.pending
            self.pending = None
            self.request_sync(direction, world, decision, resumed=True)

    def refresh(self, checked=False, *, quiet=False):
        if not self.busy:
            self.submit("正在读取存档状态", self.service.catalog,
                        lambda data: self.set_catalog(data, self.service.git and self.service.settings["remote"]),
                        interactive=not quiet)

    def background_refresh(self):
        if not self.pending and not self.wizard and not QApplication.activeModalWidget():
            self.refresh(quiet=True)

    def set_catalog(self, data, cloud_ready=True):
        self.worlds, self.cloud, self.head, self.catalog_errors = data
        self.cloud_ready = bool(cloud_ready)
        worlds = set(self.worlds) | set(self.cloud)
        if self.selected not in worlds:
            self.selected = min(worlds, default="")
        for error in self.catalog_errors:
            self.log_message(error)
        self.render_catalog()
        self.refresh_view()
        if self.pages.currentIndex() == 2 and not self.busy:
            self.history_tab_changed()

    def navigate(self, index):
        self.pages.setCurrentIndex(index)
        self.nav_group.button(index).setChecked(True)
        if index == 2:
            self.history_tab_changed()

    def select_world(self, world):
        if not world or self.selected == world or self.busy or self.pending:
            return
        self.selected = world
        if not self.busy:
            try:
                self.service.update(world=world)
            except (OSError, AppError) as error:
                self.log_message(str(error))
        self.render_catalog()
        self.refresh_view()
        if self.pages.currentIndex() == 2:
            self.history_tab_changed()

    def render_catalog(self):
        worlds = sorted(set(self.worlds) | set(self.cloud), key=str.casefold)
        for picker in (self.world_picker, self.history_picker):
            picker.blockSignals(True)
            picker.clear()
            for world in worlds:
                picker.addItem(world, world)
            if not worlds:
                picker.addItem("暂无存档", "")
            picker.setCurrentIndex(max(0, picker.findData(self.selected)))
            picker.blockSignals(False)
        for listing, source in ((self.local_list, self.worlds), (self.cloud_list, self.cloud)):
            previous = listing.currentItem()
            current = previous.data(USER) if previous else self.selected
            listing.blockSignals(True)
            listing.clear()
            for world, meta in sorted(source.items(), key=lambda pair: pair[1].farm.casefold()):
                if world not in self.worlds:
                    status = "仅云端存在"
                elif world not in self.cloud:
                    status = "仅本地存在" if self.cloud_ready else "云端待检测"
                else:
                    state = self.service.compare(world, self.worlds[world], self.cloud[world])
                    status = ("进度对齐 · 本地换主" if state == "equal" and meta.local_only and meta.digest != self.cloud[world].digest
                              else STATUS[state])
                item = QListWidgetItem(f"{meta.farm}  ·  {status}\n{meta.date}  ·  {size_label(meta.size)}  ·  {time_display(meta.changed, short=True)}")
                item.setData(USER, world)
                item.setToolTip(world)
                listing.addItem(item)
                if world == current:
                    listing.setCurrentItem(item)
            if listing.count() and not listing.currentItem():
                listing.setCurrentRow(0)
            listing.blockSignals(False)
        self.catalog_note.setText(self.catalog_errors[0] if self.catalog_errors else
                                  ("未找到有效存档。请确认已创建角色，或选择正确的 Saves。"
                                   if not worlds else ("云端状态尚未验证。" if not self.cloud_ready else "")))
        self.catalog_note.setVisible(bool(self.catalog_note.text()))

    def refresh_view(self):
        settings = self.service.settings
        local, cloud = self.worlds.get(self.selected), self.cloud.get(self.selected)
        info = local or cloud
        if info:
            self.farm.setText(info.farm + ("农场" if not info.farm.endswith("农场") else ""))
            duration = f"{info.minutes // 60} 小时 {info.minutes % 60} 分" if info.minutes else "不足 1 分钟"
            self.farm_info.setText(f"农夫 {info.farmer}   ·   {info.date}   ·   {duration}")
        else:
            self.farm.setText("未找到存档")
            self.farm_info.setText("请确认游戏已创建角色，或在设置中选择 Saves。")
        for timestamp, data in ((self.local_time, local), (self.cloud_time, cloud)):
            timestamp.setText(time_display(data.changed) if data else "—")
            timestamp.setToolTip(f"{data.date} · {data.host}" if data else "")
        verdict = self.service.compare(self.selected, local, cloud) if self.cloud_ready and info else ""
        converted = bool(local and cloud and local.digest != cloud.digest and self.service.local_only(self.selected, local))
        lead = {"upload": ("本地较新", "amber", "", "muted"),
                "download": ("", "muted", "云端较新", "blue"),
                "equal": ("本地已换主" if converted else "已同步", "green", "进度对齐" if converted else "已同步", "green"),
                "local_only": ("仅本机进度", "amber", "", "muted"),
                "conflict": ("待确认", "red", "待确认", "red")}.get(verdict, ("", "muted", "", "muted"))
        for badge, text, tone in ((self.local_status, lead[0], lead[1]), (self.cloud_status, lead[2], lead[3])):
            badge.setText(text)
            badge.setVisible(bool(text))
            set_tone(badge, tone)
        if self.pending:
            self.smart.setText("等待游戏退出或释放存档")
            self.smart_hint.setText(f"{self.pending[0]}  ·  请在游戏内保存后关闭游戏。")
        elif not self.busy:
            self.step.hide()
            self.smart.setText("⇄   一键智能同步")
            self.smart_hint.setText({"upload": "本地有新进度，点击上传至 GitHub。",
                                     "download": "云端有新进度，点击备份本地并下载。",
                                     "equal": "本地换主副本与云端进度已对齐。" if converted else "双端存档内容一致。",
                                     "local_only": "换主后的进度仅保存在此设备。",
                                     "conflict": "两端进度不同，点击比较版本。"
                                     }.get(verdict, "点击后检查本地与云端进度。" if settings["remote"] else
                                           "配置 GitHub 仓库后开始同步。"))
        self.cancel_wait.setVisible(bool(self.pending))
        game = {True: ("● 游戏运行中", "amber"), False: ("● 游戏未运行", "green"),
                None: ("● 游戏状态待检测", "muted")}[self.game_active]
        self.game_badge.setText(game[0])
        set_tone(self.game_badge, game[1])
        if self.network_failed:
            network = "● GitHub 连接失败（修复）", "red"
        elif self.service.network.proxy is not None:
            proxy = self.service.network.proxy.split("://", 1)[-1] or "直连"
            network = f"● {proxy} · {self.service.network.latency} ms", "green"
        else:
            network = "● GitHub 待检测", "muted"
        self.network_badge.setText(network[0])
        set_tone(self.network_badge, network[1])
        remote = settings["remote"].removeprefix("https://github.com/").removesuffix(".git")
        self.remote_badge.setText(f"● {remote if len(remote) <= 31 else remote[:29] + '…'}" if remote else "● 配置仓库")
        self.remote_badge.setToolTip(settings["remote"] or "打开仓库配置向导")
        set_tone(self.remote_badge, "blue" if remote else "muted")
        self.repo_details.setText(f"{settings['remote']}\n分支 {settings['branch']}  ·  "
                                  f"{self.permission or ('仓库读取通过' if self.cloud_ready else '等待连接验证')}"
                                  if remote else "尚未绑定仓库。")
        self.git_details.setText(str(self.service.git) if self.service.git else
                                 ("未检测到 Git。重新检测后可选择安装 MinGit。" if self.git_checked else "等待检测 Git。"))
        try:
            game_path, repo_path = paths(self.service.root, settings)
            self.saves_path.setText(str(game_path))
            self.repo_path.setText(str(repo_path))
            self.world_paths.setText(f"Saves  {game_path}\nGit    {repo_path}")
        except AppError as error:
            self.world_paths.setText(str(error))
        self.update_controls()

    def update_controls(self):
        if not hasattr(self, "guard"):
            return
        idle = not self.busy
        allow = idle and not self.pending
        configured = bool(self.service.git and self.service.settings["remote"])
        safe = not self.service.settings["guard"] or self.game_active is False
        self.smart.setEnabled(allow and configured and bool(self.selected))
        private = self.service.local_only(self.selected, self.worlds.get(self.selected))
        self.upload.setEnabled(allow and configured and self.selected in self.worlds and not private)
        self.upload.setToolTip("本地换主副本不参与上传，以保留云端房主。" if private else "上传当前本地存档")
        self.download.setEnabled(allow and configured and self.selected in self.cloud and safe)
        local_item = self.local_list.currentItem()
        local_world = local_item.data(USER) if local_item else ""
        local_private = self.service.local_only(local_world, self.worlds.get(local_world))
        self.local_action.setEnabled(allow and configured and bool(local_item) and not local_private)
        self.local_action.setToolTip("本地换主副本不参与上传，以保留云端房主。" if local_private else "")
        self.cloud_action.setEnabled(allow and configured and self.cloud_list.currentItem() is not None and safe)
        self.history_reload.setEnabled(allow and configured and bool(self.selected))
        self.cloud_restore.setEnabled(allow and configured and safe and self.cloud_history.currentItem() is not None)
        self.restore_snapshot.setEnabled(allow and safe and self.snapshots.currentItem() is not None)
        self.delete_snapshot.setEnabled(allow and self.snapshots.currentItem() is not None)
        self.clear_snapshots.setEnabled(allow and self.snapshots.count() > 0)
        self.cancel_wait.setEnabled(idle)
        for control in (self.dashboard_refresh, self.world_refresh, self.wizard_button, self.remote_badge, self.network_badge,
                        self.git_button, self.default_path_button, self.game_path_button, self.repo_path_button,
                        self.shortcut_button, self.proxy_mode, self.proxy_test, self.reconnect, self.limit, self.guard,
                        self.host_switch):
            control.setEnabled(allow)
        self.proxy_port.setEnabled(allow and self.proxy_mode.currentData() == "manual")
        for picker in (self.world_picker, self.history_picker):
            picker.setEnabled(allow and bool(picker.currentData()))
        if self.wizard:
            self.wizard.update_controls()

    def request_sync(self, direction, world=None, decision=None, *, resumed=False):
        world = world if isinstance(world, str) else self.selected
        if not world or self.busy:
            return
        if direction == "download" and decision is None:
            if not confirm(self, "覆盖本地存档", f"用云端最新版本覆盖 {world}？有本地存档时会先创建快照。", "备份并下载"):
                return
        self.step.setValue(0)
        self.submit("正在处理同步", lambda: self.service.sync(world, direction, decision),
                    lambda result: self.sync_done(result, world, direction, decision, resumed))

    def sync_done(self, result, world, direction, decision, resumed):
        if isinstance(result, Review):
            self.resolve_conflict(result)
            return
        if result == "wait":
            self.pending = (world, direction, decision)
            self.pending_since = time.monotonic() + 3
            if not resumed:
                self.log_message(f"等待游戏退出或释放存档 · {world}")
            return
        self.log_message(result)
        if resumed and self.tray.isVisible():
            self.tray.showMessage("星露谷存档同步", result, self.windowIcon(), 5000)
        self.refresh(quiet=True)

    def resolve_conflict(self, review):
        dialog = QDialog(self)
        dialog.setWindowTitle("比较双端进度")
        dialog.setMinimumWidth(535)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("比较双端进度", "section"))
        layout.addWidget(wrapped(review.reason))
        row = QHBoxLayout()
        for title, info in (("本地存档", review.local), ("GitHub 云端", review.cloud)):
            panel, content = card(heading=title)
            content.addWidget(wrapped(info.farm if info else "此端没有存档", "section"))
            if info:
                content.addWidget(label(info.date))
                content.addWidget(label(time_display(info.changed), "mono"))
                if info.host:
                    content.addWidget(label(info.host, "muted"))
            content.addStretch()
            row.addWidget(panel, 1)
        layout.addLayout(row)
        action = {"direction": ""}

        def choose(direction):
            action["direction"] = direction
            dialog.accept()

        download = button("备份本地并使用云端", partial(choose, "download"), tone="blue")
        upload = button("保留本地并发布到云端", partial(choose, "upload"), tone="amber")
        download.setEnabled(bool(review.cloud) and (not self.service.settings["guard"] or self.game_active is False))
        upload.setEnabled(bool(review.local) and review.allow_upload)
        cancel = button("取消", dialog.reject)
        cancel.setDefault(True)
        layout.addLayout(bar(cancel, None, upload, download))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.request_sync(action["direction"], review.world, review)

    def cancel_pending(self):
        self.pending = None
        self.log_message("已取消等待上传")
        self.refresh_view()

    def sync_list_selection(self, listing, direction):
        item = listing.currentItem()
        if item:
            self.select_world(item.data(USER))
            self.request_sync(direction, item.data(USER))

    def history_tab_changed(self, *_):
        if self.pages.currentIndex() != 2:
            return
        if self.history_tabs.currentIndex() == 0:
            self.load_history()
        else:
            self.render_snapshots()

    def load_history(self):
        self.cloud_history.clear()
        self.history_head = ""
        if not self.selected:
            self.history_note.setText("选择世界以查看提交历史。")
        elif not self.service.settings["remote"] or not self.service.git:
            self.history_note.setText("配置 GitHub 仓库后可查看云端历史。")
        elif not self.busy:
            self.history_note.setText("正在读取 GitHub 提交历史…")
            world = self.selected
            self.submit("正在读取 GitHub 历史", lambda: self.service.history(world), self.render_history)

    def render_history(self, data):
        self.history_head, commits = data
        self.cloud_history.clear()
        self.history_note.setText(f"{len(commits)} 个版本" if commits else "这个世界还没有云端版本。")
        for oid, date, author, subject in commits:
            item = QListWidgetItem(f"{subject}\n{relative_time(date)}  ·  {time_display(date)}  ·  {author}  ·  {oid[:7]}")
            item.setToolTip(oid)
            item.setData(USER, oid)
            self.cloud_history.addItem(item)
        if commits:
            self.cloud_history.setCurrentRow(0)

    def render_snapshots(self):
        self.snapshots.clear()
        backups = self.service.backups
        try:
            records = backups.list(self.selected) if self.selected else []
        except (AppError, OSError) as error:
            self.log_message(str(error))
            records = []
        self.quota.setText(f"已保存 {len(records)} / {backups.limit} 份本地快照")
        self.quota_bar.setRange(0, backups.limit)
        self.quota_bar.setValue(min(len(records), backups.limit))
        for folder, record in records:
            item = QListWidgetItem(f"{record['date']}  ·  {record['reason']}\n"
                                   f"{time_display(record['created'])}  ·  {size_label(record['size'])}")
            item.setToolTip(str(folder))
            item.setData(USER, str(folder))
            self.snapshots.addItem(item)
        if records:
            self.snapshots.setCurrentRow(0)
        self.update_controls()

    def confirm_cloud_restore(self):
        item = self.cloud_history.currentItem()
        if not item or not self.selected:
            return
        oid, world, head = item.data(USER), self.selected, self.history_head
        dialog = QMessageBox(QMessageBox.Icon.Warning, "回退云端版本",
                             f"将 {world} 恢复至提交 {oid[:7]}。当前本地存档如有变化会先备份。", parent=self)
        publish = QCheckBox("将此版本作为新提交发布到 GitHub")
        dialog.setCheckBox(publish)
        apply = dialog.addButton("恢复版本", QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() == apply:
            push = publish.isChecked()
            self.submit("正在恢复云端版本", lambda: self.service.restore_cloud(world, oid, push, head), self.action_done)

    def confirm_snapshot_restore(self):
        item = self.snapshots.currentItem()
        if not item or not self.selected:
            return
        folder, world = Path(item.data(USER)), self.selected
        if confirm(self, "恢复快照", f"将 {world} 恢复至所选快照？当前存档将先保留一份备份。", "恢复快照"):
            self.submit("正在恢复本地快照", lambda: self.service.restore_local(world, folder), self.action_done)

    def confirm_delete(self, all_snapshots):
        item = self.snapshots.currentItem()
        if not self.selected or (not all_snapshots and not item):
            return
        world = self.selected
        folder = None if all_snapshots else Path(item.data(USER))
        scope = f"{world} 的全部本地快照" if all_snapshots else "选中的本地快照"
        if confirm(self, "删除本地快照", f"永久删除{scope}？", "删除"):
            self.submit("正在删除本地快照", lambda: self.service.backups.delete(world, folder),
                        lambda _: self.render_snapshots())

    def action_done(self, message):
        self.log_message(message)
        self.refresh(quiet=True)
        if self.pages.currentIndex() == 2 and self.history_tabs.currentIndex() == 1:
            self.render_snapshots()

    def save_preference(self, **changes):
        if self.busy:
            return
        try:
            self.service.update(**changes)
        except (AppError, OSError) as error:
            self.handle_error(error, None, None, True)
        self.refresh_view()

    def set_host_switch(self, enabled):
        if enabled and not confirm(self, "启用本地换主",
                                   "下载时会把本机在同一农场中的角色切为房主。请通过 SMAPI 和 HostSwitcher 2.0.0"
                                   "打开换主后的存档，以保留原来的房屋归属和联机行为。换主副本的进度仅保存在本机。", "启用"):
            self.host_switch.blockSignals(True)
            self.host_switch.setChecked(False)
            self.host_switch.blockSignals(False)
            return
        self.save_preference(host_switch=enabled)

    def save_network_preferences(self):
        self.save_preference(proxy_mode=self.proxy_mode.currentData(), proxy_port=self.proxy_port.value(),
                             reconnect=self.reconnect.isChecked())

    def test_network(self):
        network = self.service.network
        network.proxy = network.latency = None
        self.submit("正在测试 GitHub 连通性", lambda: network.run(lambda proxy: (proxy, network.latency)),
                    lambda result: QMessageBox.information(self, "连接成功", f"{result[0] or '直连'} · {result[1]} ms"))

    def repair_network(self, checked=False, *, operation=None, callback=None):
        if self.busy:
            return
        parent = self.wizard or self
        dialog = QDialog(parent)
        dialog.setWindowTitle("GitHub 网络设置")
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("GitHub 连接修复", "section"))
        layout.addWidget(wrapped("选择代理模式后，可以立即重新测试或接着运行本次操作。"))
        mode = QComboBox()
        for caption, value in (("手动指定代理端口", "manual"), ("直连", "direct"), ("自动检测", "auto")):
            mode.addItem(caption, value)
        selected = self.service.settings["proxy_mode"]
        mode.setCurrentIndex(mode.findData("manual" if self.network_failed and selected == "auto" else selected))
        port = QSpinBox()
        port.setRange(1, 65535)
        port.setValue(self.service.settings["proxy_port"])
        port.setEnabled(mode.currentData() == "manual")
        mode.currentIndexChanged.connect(lambda _: port.setEnabled(mode.currentData() == "manual"))
        layout.addLayout(bar(mode, port, None))
        cancel = button("取消", dialog.reject)
        apply = button("保存并立即重试", dialog.accept, role="primary")
        layout.addLayout(bar(None, cancel, apply))
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.proxy_mode.blockSignals(True)
            self.proxy_port.blockSignals(True)
            self.proxy_port.setValue(port.value())
            self.proxy_mode.setCurrentIndex(self.proxy_mode.findData(mode.currentData()))
            self.proxy_mode.blockSignals(False)
            self.proxy_port.blockSignals(False)
            self.save_network_preferences()
            if operation:
                self.submit("正在按新的网络设置重试", operation, callback)
            else:
                self.test_network()

    def choose_default(self):
        self.change_game_path(default_saves(), default=True)

    def choose_game_path(self):
        current = self.service.settings["saves"] or str(default_saves())
        choice = QFileDialog.getExistingDirectory(self, "选择 Stardew Valley Saves 目录", current)
        if choice:
            self.change_game_path(Path(choice))

    def change_game_path(self, path, *, default=False):
        def change():
            self.service.validate_location(path)
            self.service.update(saves="" if default else str(path), world="")
        self.submit("正在检查 Saves 目录", change, lambda _: self.location_changed())

    def location_changed(self):
        self.selected = ""
        self.log_message("目录设置已保存")
        self.refresh()

    def choose_repo_path(self):
        current = self.service.settings["repository"] or str(self.service.root)
        choice = QFileDialog.getExistingDirectory(self, "选择新的独立 Git 仓库目录", current)
        if not choice:
            return
        alert = QMessageBox(QMessageBox.Icon.Question, "迁移 Git 仓库",
                            "可将现有仓库完整复制到新目录，也可在新目录重新获取远端版本。",
                            parent=self)
        move = alert.addButton("复制现有仓库", QMessageBox.ButtonRole.AcceptRole)
        refetch = alert.addButton("使用新目录", QMessageBox.ButtonRole.ActionRole)
        alert.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        alert.exec()
        clicked = alert.clickedButton()
        if clicked in (move, refetch):
            self.submit("正在更改独立仓库目录", lambda: self.service.change_repository(Path(choice), clicked == move),
                        lambda _: self.location_changed())

    def open_saves(self):
        try:
            game, _ = paths(self.service.root, self.service.settings)
            if not game.is_dir():
                raise AppError("当前 Saves 目录不存在。")
            os.startfile(game)
        except (AppError, OSError) as error:
            self.handle_error(error, None, None, True)

    def make_shortcut(self):
        exe = Path(sys.executable)
        args = ""
        if not getattr(sys, "frozen", False):
            exe = exe.with_name("pythonw.exe")
            args = subprocess.list2cmdline([str(self.service.root / "main.py")])
        self.submit("正在创建桌面快捷方式", lambda: shortcut(exe, args, self.service.root),
                    lambda _: QMessageBox.information(self, "已创建", "桌面已添加「星露谷存档同步」快捷方式。"))

    def show_wizard(self):
        if self.busy:
            return
        if not self.service.git:
            self.navigate(3)
            self.ensure_git()
            return
        wizard = SetupWizard(self)
        self.wizard = wizard
        wizard.exec()
        self.wizard = None
        wizard.deleteLater()
        self.refresh_view()

    def closeEvent(self, event):
        if self.busy:
            self.log_message("任务仍在运行，完成后即可关闭窗口。")
            event.ignore()
            return
        self.tray.hide()
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


class SetupWizard(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.checked_remote = None
        self.setWindowTitle("GitHub 仓库配置向导")
        self.resize(555, 310)
        self.setMinimumWidth(495)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(10)
        self.title = label("选择仓库", "heading")
        layout.addWidget(self.title)
        self.pages = QStackedWidget()
        self.mode = QComboBox()
        self.mode.addItem("绑定我的私有仓库", "existing")
        self.mode.addItem("加入好友共享仓库", "shared")
        self.mode.addItem("创建新的个人私有仓库", "create")
        first, first_layout = card()
        first_layout.addWidget(label("仓库来源", "section"))
        first_layout.addWidget(self.mode)
        first_layout.addWidget(wrapped("加入共享仓库前，请先接受仓库所有者发来的协作者邀请。"))
        first_layout.addStretch()

        second, second_layout = card()
        self.guide = wrapped("")
        second_layout.addWidget(self.guide)
        form = QFormLayout()
        self.remote = QLineEdit(window.service.settings["remote"])
        self.remote.setPlaceholderText("https://github.com/owner/repository")
        self.remote_caption = label("仓库 HTTPS 地址")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("留空时使用已有凭证")
        self.remote.textEdited.connect(self.invalidate)
        self.token.textEdited.connect(self.invalidate)
        form.addRow(self.remote_caption, self.remote)
        form.addRow("Personal Access Token", self.token)
        second_layout.addLayout(form)
        self.token_guide = button("打开 GitHub 的 Token 设置", self.open_token_settings)
        self.test_button = button("测试连接与权限", self.test, role="primary")
        second_layout.addLayout(bar(self.token_guide, None, self.test_button))
        self.connection_result = wrapped("")
        second_layout.addWidget(self.connection_result)
        second_layout.addStretch()

        third, third_layout = card()
        self.summary = wrapped("", "mono")
        third_layout.addWidget(self.summary)
        third_form = QFormLayout()
        self.branch = QLineEdit()
        self.branch.textChanged.connect(lambda _: self.update_controls())
        self.destination = QLineEdit()
        self.destination.setPlaceholderText(str(window.service.root / "Stardew-Saves-Repo"))
        self.choose = button("选择…", self.choose_folder)
        third_form.addRow("同步分支", self.branch)
        third_form.addRow("独立仓库位置", bar(self.destination, self.choose))
        third_layout.addLayout(third_form)
        third_layout.addWidget(wrapped("使用空目录或同一个远程仓库的独立副本。Token 将存入 Windows 凭据管理器。"))
        third_layout.addStretch()

        for page in (first, second, third):
            self.pages.addWidget(page)
        layout.addWidget(self.pages, 1)
        self.back = button("上一步", self.prev)
        self.cancel = button("取消", self.reject)
        self.next = button("下一步", self.advance, role="primary")
        layout.addLayout(bar(self.back, None, self.cancel, self.next))
        self.update_controls()

    def invalidate(self, *_):
        self.checked_remote = None
        self.connection_result.clear()
        self.update_controls()

    def setup_mode(self):
        self.invalidate()
        if self.mode.currentData() == "create":
            self.remote_caption.setText("新仓库名称")
            self.remote.clear()
            self.remote.setPlaceholderText("例如 stardew-saves")
            self.guide.setText("使用具有新建私有仓库权限的 Token。可使用带 repo 权限的 classic Token。")
            self.test_button.setText("创建私库并测试")
        else:
            self.remote_caption.setText("仓库 HTTPS 地址")
            self.remote.setText(self.window.service.settings["remote"])
            self.remote.setPlaceholderText("https://github.com/owner/repository")
            self.guide.setText("推荐使用只授权目标仓库的 Token。请给 Contents 读写权限。"
                               "若共享仓库无法被细粒度 Token 访问，可检查协作者邀请或使用有权访问的 classic Token。")
            self.test_button.setText("测试连接与权限")

    def test(self):
        value, token = self.remote.text().strip(), self.token.text().strip()
        creating = self.mode.currentData() == "create" and not value.startswith("https://")
        if creating and not confirm(self, "创建新的私有仓库", f"在 GitHub 帐号下创建空白私有仓库 {value}？", "创建私库"):
            return
        self.checked_remote = None
        self.connection_result.setText("正在验证 GitHub 连接…")
        if creating:
            self.window.submit("正在创建私有仓库", lambda: self.window.service.create_remote(value, token), self.created)
        else:
            self.window.submit("正在检查仓库连接与权限", lambda: self.window.service.check_remote(value, token), self.tested)

    def created(self, remote):
        self.remote.setText(remote)
        self.remote_caption.setText("仓库 HTTPS 地址")
        self.test_button.setText("测试连接与权限")
        token = self.token.text().strip()
        self.window.submit("仓库已创建，正在验证读写权限", lambda: self.window.service.check_remote(remote, token), self.tested)

    def tested(self, result):
        self.checked_remote = result
        self.connection_result.setText(result[2])
        self.window.log_message(result[2])
        self.update_controls()

    def open_token_settings(self):
        url = "https://github.com/settings/tokens" if self.mode.currentData() == "create" else "https://github.com/settings/personal-access-tokens"
        QDesktopServices.openUrl(QUrl(url))

    def choose_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "选择独立 Git 仓库目录",
                                                     self.destination.text() or str(self.window.service.root))
        if directory:
            self.destination.setText(directory)

    def advance(self):
        page = self.pages.currentIndex()
        if page == 0:
            self.setup_mode()
            self.pages.setCurrentIndex(1)
        elif page == 1 and self.checked_remote:
            remote, branch, status = self.checked_remote
            self.summary.setText(f"{remote}\n{status}")
            self.branch.setText(branch)
            self.destination.setText(self.window.service.settings["repository"])
            self.pages.setCurrentIndex(2)
        elif page == 2 and self.checked_remote:
            remote, _, status = self.checked_remote
            branch, token, destination = self.branch.text(), self.token.text().strip(), self.destination.text().strip()
            self.window.submit("正在准备独立仓库", lambda: self.window.service.bind(remote, branch, token,
                                                                                    tested=True, destination=destination),
                               lambda _: self.bound(status))
        self.update_controls()

    def bound(self, status):
        self.window.permission = status
        self.window.log_message("已绑定 GitHub 仓库")
        self.token.clear()
        self.accept()
        self.window.refresh(quiet=True)

    def prev(self):
        if self.pages.currentIndex():
            self.pages.setCurrentIndex(self.pages.currentIndex() - 1)
        self.update_controls()

    def reject(self):
        if not self.window.busy:
            self.token.clear()
            super().reject()

    def update_controls(self):
        ready = not self.window.busy
        page = self.pages.currentIndex()
        self.title.setText(("选择仓库", "验证凭证", "初始化仓库")[page])
        self.cancel.setEnabled(ready)
        self.back.setEnabled(ready and page != 0)
        for widget in (self.mode, self.remote, self.token, self.branch, self.destination, self.choose, self.token_guide):
            widget.setEnabled(ready)
        self.test_button.setEnabled(ready and bool(self.remote.text().strip()))
        self.next.setText("绑定仓库" if page == 2 else "下一步")
        self.next.setEnabled(ready and (page == 0 or (page == 1 and self.checked_remote is not None) or
                                        (page == 2 and bool(self.branch.text().strip()))))
