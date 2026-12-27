"""Multi-account workbench controller with live telemetry, group control, smart alerts, and in-app self-update."""
import ipaddress
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from pathlib import Path

from PySide6.QtCore import QLockFile, QTimer, Qt
from PySide6.QtGui import QFont, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from account_nodes import (
    NodeRuntime,
    atomic_json,
    extract_node_name,
    parse_node,
    parse_node_with_notes,
    physical_interfaces,
    require_remote_node,
    seal,
    unseal,
)
from Libs.account_telemetry import clear_worker_status, read_worker_status, send_stop_live_command
from Libs.app_paths import current_executable_path
from Libs.desktop_integration import create_desktop_shortcut, set_windows_app_id
from Libs.smart_alerts import (
    dispatch_alert,
    load_smart_settings,
    save_smart_settings,
    send_webhook,
)
from Updater import VersionChecker

UPDATE_CHECK_INTERVAL_DAYS = 3
UPDATE_CHECK_INTERVAL_SECONDS = UPDATE_CHECK_INTERVAL_DAYS * 24 * 3600


def _is_frozen():
    return bool(getattr(sys, 'frozen', False) or globals().get('__compiled__'))


def base_dir():
    return Path(current_executable_path()).parent if _is_frozen() else Path(__file__).parent


def _app_version():
    try:
        from _version import __version__
        return str(__version__)
    except Exception:
        return '3.4.0'


def _app_icon():
    root = base_dir()
    for candidate in (root / 'assets' / 'app-icon.ico', root / 'assets' / 'app-icon.png'):
        if candidate.is_file():
            return QIcon(str(candidate))
    return QIcon()


def configure_fluent_theme():
    app = QApplication.instance()
    if app is None:
        return
    if sys.platform == 'win32':
        for name in ('msyh.ttc', 'msyhbd.ttc'):
            file = Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts' / name
            if file.is_file():
                QFontDatabase.addApplicationFont(str(file))
        font = QFont('Microsoft YaHei')
        font.setPointSize(10)
        app.setFont(font)


def make_job(*processes):
    if sys.platform != 'win32':
        return None
    import win32api
    import win32con
    import win32job

    job = win32job.CreateJobObject(None, 'TikTokChannel-' + secrets.token_hex(16))
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info['BasicLimitInformation']['LimitFlags'] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    try:
        for p in processes:
            h = win32api.OpenProcess(
                win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE, False, p.pid
            )
            try:
                win32job.AssignProcessToJobObject(job, h)
            finally:
                h.Close()
        return job
    except Exception:
        job.Close()
        raise RuntimeError('无法建立账号进程生命周期隔离，未启动直播窗口') from None


def saved_nodes(account):
    if 'nodes' in account:
        return list(account['nodes'])
    if account.get('node_cipher'):
        return [
            {
                'id': 'original',
                'name': '原有节点',
                **{key: account.get(key, '') for key in ('node_cipher', 'node_type', 'interface')},
            }
        ]
    return []


class NodeEditor(QDialog):
    def __init__(self, parent, account):
        super().__init__(parent)
        self.setWindowTitle('节点管理 · ' + account['name'])
        self.resize(610, 340)
        self.nodes = saved_nodes(account)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel('选择已保存的节点，或新增一个节点。'))
        self.selection = QComboBox()
        self.selection.addItem('＋ 新增节点', None)
        for record in self.nodes:
            self.selection.addItem(record['name'] + ' · ' + record['node_type'], record['id'])
        active = self.selection.findData(account.get('active_node_id', 'original'))
        self.selection.setCurrentIndex(max(0, active))
        layout.addWidget(self.selection)
        self.name = QLineEdit()
        self.name.setPlaceholderText('节点名称，例如：美国 01')
        self.name.setMaxLength(80)
        layout.addWidget(self.name)
        self.input = QLineEdit()
        self.input.setEchoMode(QLineEdit.Password)
        self.input.setPlaceholderText('粘贴节点分享链接（自动识别纠错：pinSHA256 / 自签名 / ALPN / 备注名）')
        self.input.textChanged.connect(self._auto_fill_name_from_link)
        layout.addWidget(self.input)
        layout.addWidget(QLabel('物理出口网卡（不借用电脑 v2ray / TUN）：'))
        self.interface_combo = QComboBox()
        self.interface_combo.addItems(parent.interfaces)
        layout.addWidget(self.interface_combo)
        hint = QLabel('新增节点会保留旧记录，并自动兼容常见非标准参数（如 pinSHA256 / 混合 ALPN / 多余空格）。链接在本机加密保存，不回显。')
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        cancel = QPushButton('取消')
        cancel.clicked.connect(self.reject)
        self.apply = QPushButton()
        self.apply.clicked.connect(self.save)
        row.addStretch()
        row.addWidget(cancel)
        row.addWidget(self.apply)
        layout.addLayout(row)
        self.correction_notes = []
        self.selection.currentIndexChanged.connect(self.update_selection)
        self.update_selection()

    def _auto_fill_name_from_link(self, text):
        if self.selected_node() is not None:
            return
        if not self.name.text().strip():
            guessed = extract_node_name(text)
            if guessed:
                self.name.setText(guessed)

    def selected_node(self):
        return next((n for n in self.nodes if n['id'] == self.selection.currentData()), None)

    def update_selection(self):
        node = self.selected_node()
        self.name.setText(node['name'] if node else '')
        self.input.clear()
        self.input.setVisible(node is None)
        self.interface_combo.setCurrentIndex(0)
        if node and node['interface']:
            if self.interface_combo.findText(node['interface']) < 0:
                self.interface_combo.addItem(node['interface'])
            self.interface_combo.setCurrentText(node['interface'])
        self.apply.setText('保存并选用' if node else '新增并选用')

    def save(self):
        node = self.selected_node()
        name = self.name.text().strip()
        if not name and node is None:
            name = extract_node_name(self.input.text())
            if name:
                self.name.setText(name)
        if not name:
            QMessageBox.warning(self, '节点未保存', '请填写节点名称。')
            return
        interface = self.interface_combo.currentText()
        if interface not in self.parent().interfaces and (not node or interface != node['interface']):
            QMessageBox.warning(self, '节点未保存', '请选择可用的物理网卡。')
            return
        self.correction_notes = []
        if node:
            self.record = {**node, 'name': name, 'interface': interface}
        else:
            link = self.input.text().strip()
            try:
                parsed, notes = parse_node_with_notes(link)
                require_remote_node(parsed)
                cipher = seal(link)
                self.correction_notes = notes
            except ValueError as exc:
                QMessageBox.warning(self, '节点未保存', str(exc))
                return
            except Exception:
                QMessageBox.warning(self, '节点未保存', '无法读取或加密该节点，请检查分享链接。')
                return
            self.record = {
                'id': uuid.uuid4().hex,
                'name': name,
                'interface': interface,
                'node_cipher': cipher,
                'node_type': parsed['type'],
            }
        self.accept()


class SmartAlertSettingsDialog(QDialog):
    """Configure TTS voice alerts, mobile Webhook notifications, and auto-stop rules."""

    WEBHOOK_TYPES = [
        ('自动识别（飞书 / 钉钉 / 企微 / TG / Bark）', 'auto'),
        ('飞书机器人 Webhook', 'feishu'),
        ('钉钉机器人 Webhook', 'dingtalk'),
        ('企业微信机器人 Webhook', 'wecom'),
        ('Telegram Bot sendMessage URL', 'telegram'),
        ('Bark（iOS 推送）', 'bark'),
        ('通用 JSON Webhook', 'generic'),
    ]

    def __init__(self, parent, settings: dict):
        super().__init__(parent)
        self.setWindowTitle('智能风控与手机推送设置')
        self.resize(560, 420)
        self.result_settings = dict(settings)

        layout = QVBoxLayout(self)
        intro = QLabel('所有账号共享此风控策略：检测到 60 秒安全违规、严重违规止损或节点掉线时自动触发。')
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.tts_cb = QCheckBox('启用语音播报（TTS 直接念出具体违规账号，多开无需盯屏）')
        self.tts_cb.setChecked(bool(settings.get('tts_enabled', True)))
        layout.addWidget(self.tts_cb)

        self.severe_stop_cb = QCheckBox('检测到高危/严重违规关键词时，自动关播止损')
        self.severe_stop_cb.setChecked(bool(settings.get('auto_stop_on_severe_violation', False)))
        layout.addWidget(self.severe_stop_cb)

        form = QFormLayout()
        self.threshold_spin = QSpinBox()
        self.threshold_spin.setRange(0, 10)
        self.threshold_spin.setValue(int(settings.get('auto_stop_on_violation_threshold', 0) or 0))
        self.threshold_spin.setSpecialValueText('0（不自动关播）')
        form.addRow('活跃违规数量达到此值自动关播：', self.threshold_spin)

        self.webhook_cb = QCheckBox('启用手机端 Webhook 远程推送')
        self.webhook_cb.setChecked(bool(settings.get('webhook_enabled', False)))
        layout.addWidget(self.webhook_cb)

        self.type_combo = QComboBox()
        for label, value in self.WEBHOOK_TYPES:
            self.type_combo.addItem(label, value)
        idx = self.type_combo.findData(settings.get('webhook_type', 'auto'))
        self.type_combo.setCurrentIndex(max(0, idx))
        form.addRow('推送渠道：', self.type_combo)

        self.url_edit = QLineEdit(str(settings.get('webhook_url', '') or ''))
        self.url_edit.setPlaceholderText('粘贴飞书 / 钉钉 / 企业微信 / Bark / Telegram Webhook 地址')
        form.addRow('Webhook 地址：', self.url_edit)

        self.tg_chat_edit = QLineEdit(str(settings.get('telegram_chat_id', '') or ''))
        self.tg_chat_edit.setPlaceholderText('仅 Telegram 需要填写 Chat ID，其他渠道留空')
        form.addRow('Telegram Chat ID：', self.tg_chat_edit)
        layout.addLayout(form)

        self.test_status = QLabel('')
        self.test_status.setWordWrap(True)
        layout.addWidget(self.test_status)

        row = QHBoxLayout()
        test_btn = QPushButton('发送测试推送')
        cancel_btn = QPushButton('取消')
        save_btn = QPushButton('保存策略')
        save_btn.setObjectName('primary')
        test_btn.clicked.connect(self._test_push)
        cancel_btn.clicked.connect(self.reject)
        save_btn.clicked.connect(self._save)
        row.addWidget(test_btn)
        row.addStretch()
        row.addWidget(cancel_btn)
        row.addWidget(save_btn)
        layout.addLayout(row)

    def _test_push(self):
        ok, msg = send_webhook(
            self.url_edit.text().strip(),
            '【测试推送】TikTok 直播工作台',
            '手机端远程告警通道连接正常，后续违规与异常将实时推送至此。',
            webhook_type=self.type_combo.currentData(),
            telegram_chat_id=self.tg_chat_edit.text().strip(),
        )
        self.test_status.setText(('✅ ' if ok else '❌ ') + msg)

    def _save(self):
        self.result_settings = {
            'tts_enabled': self.tts_cb.isChecked(),
            'webhook_enabled': self.webhook_cb.isChecked(),
            'webhook_type': self.type_combo.currentData(),
            'webhook_url': self.url_edit.text().strip(),
            'telegram_chat_id': self.tg_chat_edit.text().strip(),
            'auto_stop_on_violation_threshold': int(self.threshold_spin.value()),
            'auto_stop_on_severe_violation': self.severe_stop_cb.isChecked(),
        }
        self.accept()


class Manager(QDialog):
    def __init__(self, *, enable_auto_update=True):
        super().__init__()
        self.setWindowTitle(f'通道直播 · 多账号独立通道工作台 v{_app_version()}')
        self.setWindowIcon(_app_icon())
        self.resize(1240, 820)
        self.root = base_dir()
        self.data = self.root / 'Data'
        if not (self.data / 'accounts.json').exists():
            legacy_data = self.root.parent / '通道直播' / 'Data'
            if legacy_data.is_dir() and (legacy_data / 'accounts.json').exists():
                import shutil
                try:
                    shutil.copytree(legacy_data, self.data, dirs_exist_ok=True)
                except OSError:
                    pass
        self.data.mkdir(exist_ok=True)
        self.state_file = self.data / 'manager-state.json'
        self.smart_settings_file = self.data / 'smart-settings.json'
        self.smart_settings = load_smart_settings(self.smart_settings_file)
        self.interface_error = ''
        try:
            self.interfaces = physical_interfaces()
        except Exception:
            self.interfaces = []
            self.interface_error = '未能读取真实网卡'
        self.file = self.data / 'accounts.json'
        self.events = queue.Queue()
        self.running = {}
        self.pending = set()
        self.telemetry = {}
        self._handled_alert_seq = {}
        self.closed = False
        self.core_updating = False
        self.app_update_in_flight = False
        self.self_update_in_flight = False
        self.last_update_check_ts = self._load_last_update_check_ts()

        if self.file.exists():
            try:
                self.accounts = json.loads(self.file.read_text(encoding='utf-8'))['accounts']
            except Exception:
                raise RuntimeError('账号列表无法读取，请保留 Data 目录并联系修复，未覆盖原数据')
        else:
            self.accounts = [
                {'id': uuid.uuid4().hex, 'name': f'账号 {i}', 'node_cipher': '', 'node_type': ''}
                for i in (1, 2)
            ]
            self.save()

        self.setStyleSheet('''
            QDialog { background:#f1f3fa; color:#182740; }
            QFrame#header { background:#18243e; }
            QFrame#header QLabel { color:white; background:transparent; }
            QFrame#sidebar { background:white; border-right:1px solid #e4e7f0; }
            QFrame#card { background:white; border:1px solid #e2e6f0; border-radius:16px; }
            QLabel { border:0; background:transparent; }
            QPushButton { padding:9px 14px; border:1px solid #dfe3ef; border-radius:8px; background:white; color:#243653; }
            QPushButton:hover { background:#efebff; border-color:#9a85dc; }
            QPushButton#primary { background:#7a60cc; color:white; border:0; font-weight:600; }
            QPushButton#primary:hover { background:#684eb8; }
            QPushButton#danger { color:#b42318; border-color:#f0c7c3; }
            QPushButton#danger:hover { background:#fef3f2; border-color:#d92d20; }
            QPushButton#success { background:#0f766e; color:white; border:0; font-weight:600; }
            QPushButton#success:hover { background:#115e59; }
            QScrollArea { border:0; background:transparent; }
        ''')

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QFrame()
        header.setObjectName('header')
        head = QHBoxLayout(header)
        head.setContentsMargins(24, 18, 24, 18)
        head.setSpacing(12)

        logo_png = self.root / 'assets' / 'app-icon.png'
        if logo_png.is_file():
            logo_lbl = QLabel()
            pix = QPixmap(str(logo_png)).scaled(44, 44, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            logo_lbl.setPixmap(pix)
            logo_lbl.setFixedSize(44, 44)
            head.addWidget(logo_lbl)

        brand = QLabel('通道直播\n独立账号 · 独立节点 · 60 秒安全提醒 · 定时关播 · OBS 联动 · 共享 API')
        brand.setStyleSheet('font-size:17px;font-weight:600')
        head.addWidget(brand)
        head.addStretch()
        for title, action in [
            ('签名 API', self.edit_shared_api),
            ('风控与推送', self.edit_smart_settings),
            ('桌面快捷方式', self.create_shortcut),
            ('检查更新', lambda: self.check_app_updates(manual=True)),
            ('检测内核', self.maybe_update_core),
            ('＋ 添加账号', self.add),
        ]:
            button = QPushButton(title)
            button.clicked.connect(action)
            head.addWidget(button)
        layout.addWidget(header)

        body = QHBoxLayout()
        body.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(235)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(24, 28, 22, 24)
        label = QLabel('CONTROL CENTER')
        label.setStyleSheet('color:#8998af;font-size:11px')
        side.addWidget(label)
        title = QLabel('实时总览')
        title.setStyleSheet('font-size:23px;font-weight:600')
        side.addWidget(title)
        self.overview = QLabel()
        self.overview.setStyleSheet('color:#364b6e;font-size:13px')
        self.overview.setWordWrap(True)
        side.addWidget(self.overview)
        side.addStretch()
        detail = QLabel(
            '● 智能多账号隔离通道\n\n'
            '登录、设备、节点与端口完全隔离。\n'
            '统一 API 共用套餐额度。\n'
            '60 秒安全提醒 + 语音/手机推送。\n'
            'OBS 联动 + 定时关播 + 自动止损。\n'
            '每 3 天自动检测并一键热更新。\n\n'
            '节点异常不会改为直连。'
        )
        detail.setWordWrap(True)
        detail.setStyleSheet('color:#32968f')
        side.addWidget(detail)
        body.addWidget(sidebar)

        workspace = QWidget()
        content = QVBoxLayout(workspace)
        content.setContentsMargins(28, 24, 28, 16)
        top_row = QHBoxLayout()
        title_box = QVBoxLayout()
        caption = QLabel('账号工作区')
        caption.setStyleSheet('font-size:26px;font-weight:600')
        title_box.addWidget(caption)
        hint = QLabel('卡片实时显示直播状态、定时关播倒计时与违规数；支持一键启动全部与一键安全关播。')
        hint.setWordWrap(True)
        hint.setStyleSheet('color:#8090ae')
        title_box.addWidget(hint)
        top_row.addLayout(title_box, 1)

        self.launch_all_btn = QPushButton('一键启动全部')
        self.launch_all_btn.setObjectName('success')
        self.launch_all_btn.clicked.connect(self.launch_all_accounts)
        top_row.addWidget(self.launch_all_btn)

        self.stop_all_live_btn = QPushButton('一键全部安全关播')
        self.stop_all_live_btn.setObjectName('danger')
        self.stop_all_live_btn.clicked.connect(self.stop_all_live_streams)
        top_row.addWidget(self.stop_all_live_btn)
        content.addLayout(top_row)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.card_host = QWidget()
        self.card_layout = QVBoxLayout(self.card_host)
        self.card_layout.setContentsMargins(0, 8, 8, 8)
        self.card_layout.setSpacing(16)
        self.scroll.setWidget(self.card_host)
        content.addWidget(self.scroll, 1)
        body.addWidget(workspace, 1)
        layout.addLayout(body, 1)

        self.status = QLabel('尚未打开直播窗口。')
        self.status.setWordWrap(True)
        self.status.setStyleSheet('background:#18243e;color:white;padding:12px 24px;')
        layout.addWidget(self.status)

        self.table = QTableWidget(0, 4, self)
        self.table.hide()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)

        self.update_timer = QTimer(self)
        self.update_timer.setInterval(3600 * 1000)
        self.update_timer.timeout.connect(self.check_app_updates_if_due)

        self.refresh()
        if enable_auto_update:
            self.update_timer.start()
            QTimer.singleShot(1500, self.check_app_updates_if_due)

    def _load_last_update_check_ts(self):
        try:
            data = json.loads(self.state_file.read_text(encoding='utf-8'))
            return float(data.get('last_update_check_ts', 0.0) or 0.0)
        except (OSError, ValueError, TypeError):
            return 0.0

    def _save_last_update_check_ts(self, ts):
        self.last_update_check_ts = float(ts)
        try:
            atomic_json(self.state_file, {'last_update_check_ts': self.last_update_check_ts})
        except OSError:
            pass

    def is_app_update_due(self, now=None):
        current = time.time() if now is None else float(now)
        if self.last_update_check_ts <= 0:
            return True
        return (current - self.last_update_check_ts) >= UPDATE_CHECK_INTERVAL_SECONDS

    def check_app_updates_if_due(self):
        if self.is_app_update_due():
            self.check_app_updates(manual=False)

    def check_app_updates(self, manual=False):
        if self.app_update_in_flight or self.self_update_in_flight:
            if manual:
                self.status.setText('正在检查或执行程序更新，请稍候…')
            return
        self.app_update_in_flight = True
        if manual:
            self.status.setText('正在检查程序更新…')

        def work():
            result = VersionChecker.check_update_result()
            self.events.put((None, True, ('app_update', manual, result)))

        threading.Thread(target=work, daemon=True).start()

    def _handle_app_update_result(self, manual, result):
        self.app_update_in_flight = False
        if result.get('ok'):
            self._save_last_update_check_ts(time.time())
        if result.get('update_available'):
            latest = result.get('latest_version') or result.get('latest', '')
            url = result.get('url', '')
            download_url = result.get('download_url', '')
            self.status.setText(f'发现新版本 v{latest}，支持一键自动更新。')
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Information)
            box.setWindowTitle('发现新版本')
            box.setText(
                f'检测到新版本 v{latest}（当前版本 v{_app_version()}）。\n'
                '自动更新会校验安装包并完整保留 Data 目录下的所有账号、节点与 API 配置。'
            )
            auto_btn = None
            if _is_frozen() and sys.platform == 'win32' and download_url:
                auto_btn = box.addButton('立即自动更新', QMessageBox.AcceptRole)
            web_btn = box.addButton('打开下载页', QMessageBox.ActionRole)
            box.addButton('稍后', QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if auto_btn is not None and clicked is auto_btn:
                self._start_in_app_update(result)
            elif clicked is web_btn and url:
                webbrowser.open(url)
            return
        if manual:
            if result.get('ok'):
                self.status.setText(f'当前已是最新版本（v{_app_version()}）。')
                QMessageBox.information(self, '检查更新', f'当前已是最新版本（v{_app_version()}）。')
            else:
                self.status.setText('检查程序更新失败，请检查网络连接。')
                QMessageBox.warning(self, '检查更新', '暂时无法连接更新服务器，请稍后重试。')

    def _start_in_app_update(self, release_info: dict):
        if self.running or self.pending or self.core_updating:
            QMessageBox.information(
                self,
                '请先关闭直播窗口',
                '自动更新需要替换程序文件，请先正常关闭所有账号的直播窗口，再点击“检查程序更新”执行一键更新。',
            )
            return
        download_url = str(release_info.get('download_url') or '').strip()
        if not download_url:
            webbrowser.open(release_info.get('url') or '')
            return
        latest = release_info.get('latest_version') or release_info.get('latest', '')
        expected_size = int(release_info.get('asset_size') or 0)
        expected_sha256 = str(release_info.get('sha256') or '')
        self.self_update_in_flight = True
        self.status.setText(f'正在下载新版本 v{latest}…')

        def work():
            try:
                from Libs.self_updater import (
                    download_and_verify_zip,
                    launch_windows_self_update,
                    stage_update_zip,
                )

                import tempfile
                cache_dir = Path(tempfile.gettempdir()) / 'TongdaoLiveUpdate'
                zip_path = cache_dir / f'update-{latest}.zip'
                stage_dir = cache_dir / 'staged'

                def on_progress(done, total):
                    if total > 0:
                        pct = int(done * 100 / total)
                        self.events.put((None, True, ('update_progress', f'正在下载新版本 v{latest}（{pct}%）…')))

                download_and_verify_zip(
                    download_url,
                    zip_path,
                    expected_size=expected_size,
                    expected_sha256=expected_sha256,
                    progress_cb=on_progress,
                )
                self.events.put((None, True, ('update_progress', f'正在校验并解压 v{latest}…')))
                staged_root = stage_update_zip(zip_path, stage_dir)
                exe_name = Path(current_executable_path()).name
                if exe_name.lower() in ('python.exe', 'pythonw.exe', ''):
                    exe_name = 'TiktokStreamKeyGenerator.exe'
                launch_windows_self_update(self.root, staged_root, exe_name)
                self.events.put((None, True, ('update_ready', latest)))
            except Exception as exc:
                self.events.put((None, True, ('update_failed', str(exc))))

        threading.Thread(target=work, daemon=True, name='tk-self-update').start()

    def edit_smart_settings(self):
        dialog = SmartAlertSettingsDialog(self, self.smart_settings)
        if dialog.exec() == QDialog.Accepted:
            self.smart_settings = save_smart_settings(self.smart_settings_file, dialog.result_settings)
            self.refresh()
            self.status.setText('智能风控与手机推送策略已保存并立即生效。')

    def create_shortcut(self):
        ok, msg = create_desktop_shortcut(self.root, shortcut_name='通道直播', include_start_menu=True)
        self.status.setText(msg)
        if ok:
            QMessageBox.information(self, '创建桌面快捷方式', msg)
        else:
            QMessageBox.warning(self, '创建桌面快捷方式', msg)

    def has_shared_api(self):
        path = self.data / 'shared-api.json'
        if not path.exists():
            return False
        try:
            from Libs.local_security import load_record
            record = load_record(path, {})
            return bool(isinstance(record, dict) and str(record.get('rapidapi_key', '')).strip())
        except Exception:
            return False

    def _latest_shared_quota(self):
        best_rem = None
        best_lim = None
        for info in self.telemetry.values():
            rem = info.get('rapidapi_remaining')
            lim = info.get('rapidapi_limit')
            if rem is not None and lim:
                best_rem = rem
                best_lim = lim
                break
        return best_rem, best_lim

    def rtmp_port_for(self, index):
        return 19350 + index * 100

    def card_action(self, index, action):
        self.table.selectRow(index)
        action()

    def render_cards(self):
        shared_configured = self.has_shared_api()
        rem, lim = self._latest_shared_quota()
        snapshot = (
            shared_configured,
            rem,
            lim,
            self.smart_settings.get('tts_enabled'),
            self.smart_settings.get('webhook_enabled'),
            tuple(
                (
                    a['id'],
                    a['name'],
                    a.get('node_name'),
                    a.get('node_type'),
                    bool(a.get('node_cipher')),
                    a.get('interface'),
                    a['id'] in self.pending,
                    a['id'] in self.running,
                    self.rtmp_port_for(i),
                    bool((self.telemetry.get(a['id']) or {}).get('is_live', False)),
                    bool((self.telemetry.get(a['id']) or {}).get('is_paused', False)),
                    str((self.telemetry.get(a['id']) or {}).get('account_username', '')),
                    str((self.telemetry.get(a['id']) or {}).get('countdown_text', '')),
                    int((self.telemetry.get(a['id']) or {}).get('active_violation_count', 0) or 0),
                    bool((self.telemetry.get(a['id']) or {}).get('obs_enabled', False)),
                )
                for i, a in enumerate(self.accounts)
            ),
        )
        if snapshot == getattr(self, '_card_snapshot', None):
            return
        self._card_snapshot = snapshot
        while self.card_layout.count():
            item = self.card_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()

        live_count = sum(1 for aid in self.running if (self.telemetry.get(aid) or {}).get('is_live'))
        total_violations = sum(
            int((self.telemetry.get(aid) or {}).get('active_violation_count', 0) or 0)
            for aid in self.running
        )
        api_text = '已配置（全局共享）' if shared_configured else '未配置'
        if rem is not None and lim:
            low_tag = ' ⚠️ 偏低' if rem <= max(50, int(lim * 0.1)) else ''
            api_text += f'\n剩余额度：{rem} / {lim}{low_tag}'
        alert_status = (
            f'语音：{"开" if self.smart_settings.get("tts_enabled") else "关"}  '
            f'推送：{"开" if self.smart_settings.get("webhook_enabled") else "关"}'
        )
        self.overview.setText(
            f'账号总数：{len(self.accounts)} 个\n'
            f'窗口已打开：{len(self.running)} 个\n'
            f'正在直播：{live_count} 个\n'
            f'活跃违规：{total_violations} 条\n\n'
            f'统一签名 API\n{api_text}\n\n'
            f'智能风控\n{alert_status}'
        )

        for i, a in enumerate(self.accounts):
            aid = a['id']
            info = self.telemetry.get(aid) or {}
            is_live = aid in self.running and bool(info.get('is_live'))
            is_paused = aid in self.running and bool(info.get('is_paused'))
            active_v = int(info.get('active_violation_count', 0) or 0) if aid in self.running else 0
            username = str(info.get('account_username', '') or '').strip()
            countdown = str(info.get('countdown_text', '') or '').strip()
            obs_on = bool(info.get('obs_enabled', False))

            card = QFrame()
            card.setObjectName('card')
            box = QVBoxLayout(card)
            box.setContentsMargins(24, 18, 24, 18)
            box.setSpacing(12)

            title_row = QHBoxLayout()
            title_text = a['name'] + (f'  ({username})' if username else '')
            title = QLabel(title_text)
            title.setStyleSheet('font-size:20px;font-weight:600')
            title_row.addWidget(title)
            title_row.addStretch()

            if is_live:
                badge_text = '● 直播暂停中' if is_paused else '● 正在直播'
                badge_style = 'background:#fef3c7;color:#92400e;padding:4px 10px;border-radius:10px;font-weight:600;' if is_paused else 'background:#dcfce7;color:#166534;padding:4px 10px;border-radius:10px;font-weight:600;'
            elif aid in self.pending:
                badge_text = '○ 正在准备…'
                badge_style = 'background:#e0e7ff;color:#3730a3;padding:4px 10px;border-radius:10px;'
            elif aid in self.running:
                badge_text = '○ 窗口已打开 · 未开播'
                badge_style = 'background:#f1f5f9;color:#475569;padding:4px 10px;border-radius:10px;'
            else:
                badge_text = '○ 尚未打开'
                badge_style = 'background:#f1f5f9;color:#64748b;padding:4px 10px;border-radius:10px;'
            badge = QLabel(badge_text)
            badge.setStyleSheet(badge_style)
            title_row.addWidget(badge)

            if active_v > 0:
                v_badge = QLabel(f'⚠ 活跃违规：{active_v} 条')
                v_badge.setStyleSheet('background:#fee2e2;color:#b91c1c;padding:4px 10px;border-radius:10px;font-weight:600;')
                title_row.addWidget(v_badge)
            box.addLayout(title_row)

            sub_parts = ['60 秒安全提醒']
            if countdown:
                sub_parts.append(countdown)
            else:
                sub_parts.append('支持定时关播')
            if obs_on:
                sub_parts.append('OBS 联动已启用')
            status = QLabel('  ·  '.join(sub_parts))
            status.setStyleSheet('color:#6b7d9d')
            box.addWidget(status)

            node = (
                (a.get('node_name', '原有节点') + ' · ' + a.get('node_type', ''))
                if a.get('node_cipher')
                else '尚未配置节点'
            )
            port = self.rtmp_port_for(i)
            line = QLabel(
                f'线路  /  {node}\n'
                f'物理出口：{a.get("interface", "未选择")}  ·  本地推流端口：{port}（竖屏 {port + 1}）  ·  区域自动检测'
            )
            line.setStyleSheet('color:#27868e;background:#eff8f8;padding:11px;border-radius:7px;')
            box.addWidget(line)

            row = QHBoxLayout()
            for btn_title, action in [
                ('主播控制台', self.launch),
                ('节点管理', self.edit_node),
                ('检测出口', self.test_node),
                ('重命名', self.rename),
                ('目录', self.open_folder),
                ('删除', self.remove_account),
            ]:
                button = QPushButton(btn_title)
                if btn_title == '主播控制台':
                    button.setObjectName('primary')
                elif btn_title == '删除':
                    button.setObjectName('danger')
                button.clicked.connect(
                    lambda checked=False, index=i, fn=action: self.card_action(index, fn)
                )
                row.addWidget(button)
            row.addStretch()
            box.addLayout(row)
            self.card_layout.addWidget(card)
        self.card_layout.addStretch()

    def launch_all_accounts(self):
        candidates = [
            a for a in self.accounts
            if a.get('node_cipher') and a['id'] not in self.running and a['id'] not in self.pending
        ]
        if not candidates:
            self.status.setText('没有待启动的已配置节点账号。')
            return
        for a in candidates:
            self.open_account(a)
        self.status.setText(f'正在批量启动 {len(candidates)} 个账号的独立直播窗口…')

    def stop_all_live_streams(self):
        live_accounts = [
            a for a in self.accounts
            if a['id'] in self.running and (self.telemetry.get(a['id']) or {}).get('is_live')
        ]
        if not live_accounts:
            QMessageBox.information(self, '一键安全关播', '当前没有正在直播的账号。')
            return
        reply = QMessageBox.question(
            self,
            '确认一键全部安全关播',
            f'当前有 {len(live_accounts)} 个账号正在直播，确定立即全部安全关播并停止已联动的 OBS 推流吗？',
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        for a in live_accounts:
            send_stop_live_command(self.profile(a))
        self.status.setText(f'已向 {len(live_accounts)} 个直播中账号下发安全关播指令。')

    def edit_shared_api(self):
        if self.running or self.pending or self.core_updating:
            QMessageBox.information(self, '签名 API', '请先关闭账号窗口并等待操作完成，再更换统一 API。')
            return
        key, ok = QInputDialog.getText(
            self,
            '统一签名 API',
            '所有账号共用这把 RapidAPI Key 和套餐额度。\n粘贴新 Key；留空可采用当前所选账号已保存的 Key。',
            QLineEdit.Password,
        )
        if not ok:
            return
        try:
            from Libs.local_security import reveal_config, save_record

            key = key.strip()
            if not key:
                a = self.selected()
                if not a:
                    return
                config = self.profile(a) / 'config.json'
                key = reveal_config(json.loads(config.read_text(encoding='utf-8'))).get('rapidapi_key', '').strip()
            if not key:
                raise ValueError('No key')
            save_record(self.data / 'shared-api.json', {'rapidapi_key': key})
        except Exception:
            QMessageBox.warning(self, 'API 未保存', '无法取得或加密保存 API Key，请粘贴有效 Key 后重试。')
            return
        self.refresh()
        self.status.setText('统一 API 已加密保存。下次打开的所有账号窗口共用此 Key；额度按同一套餐累计。')

    def maybe_update_core(self):
        if self.running or self.pending or self.core_updating:
            QMessageBox.information(self, '检测内核更新', '请先关闭账号窗口并等待正在运行的操作完成。')
            return
        core = self.root / 'Core/sing-box.exe'
        if not core.is_file():
            QMessageBox.warning(self, '未找到内核', '未在 Core/sing-box.exe 找到 sing-box 内核文件。')
            return
        self.core_updating = True
        self.status.setText('正在检查 sing-box 内核更新…')
        records = [n for a in self.accounts for n in saved_nodes(a)]
        interfaces = list(self.interfaces)

        def work():
            try:
                from core_update import update

                nodes = []
                for n in records:
                    if n['interface'] not in interfaces:
                        raise ValueError('Saved interface unavailable')
                    node = parse_node(unseal(n['node_cipher']))
                    require_remote_node(node)
                    nodes.append((node, n['interface']))
                message = update(core, nodes, interfaces)
            except Exception:
                message = '内核更新未应用，继续使用原内核。'
            self.events.put((None, True, ('core', message)))

        threading.Thread(target=work, daemon=True).start()

    def profile(self, a):
        return self.data / 'profiles' / a['id']

    def save(self):
        atomic_json(self.file, {'version': 1, 'accounts': self.accounts})

    def selected(self):
        row = self.table.currentRow()
        if not 0 <= row < len(self.accounts):
            QMessageBox.information(self, '选择账号', '请先选择一个账号。')
            return None
        return self.accounts[row]

    def refresh(self):
        selected = self.table.currentRow()
        self.table.setRowCount(len(self.accounts))
        for i, a in enumerate(self.accounts):
            state = '正在准备…' if a['id'] in self.pending else '窗口已打开' if a['id'] in self.running else '未打开'
            node_desc = (
                a.get('node_name', '原有节点') + ' · ' + a.get('node_type', '')
                if a.get('node_cipher')
                else '未配置'
            )
            for j, text in enumerate((a['name'], node_desc, state, '60 秒安全提醒')):
                self.table.setItem(i, j, QTableWidgetItem(text))
        if self.accounts:
            self.table.selectRow(max(0, min(selected, len(self.accounts) - 1)))
        self.render_cards()

    def editable(self, a):
        if a['id'] in self.running or a['id'] in self.pending:
            QMessageBox.information(self, '账号正在使用', '请先正常关闭此账号的直播窗口，再修改节点或名称。')
            return False
        return True

    def add(self):
        name, ok = QInputDialog.getText(self, '添加账号', '账号备注：')
        if ok and name.strip():
            self.accounts.append(
                {'id': uuid.uuid4().hex, 'name': name.strip(), 'node_cipher': '', 'node_type': ''}
            )
            self.save()
            self.refresh()

    def rename(self):
        a = self.selected()
        if not a or not self.editable(a):
            return
        name, ok = QInputDialog.getText(self, '账号备注', '备注名称：', text=a['name'])
        if ok and name.strip():
            a['name'] = name.strip()
            self.save()
            self.refresh()

    def remove_account(self):
        a = self.selected()
        if not a or not self.editable(a):
            return
        if len(self.accounts) <= 1:
            QMessageBox.information(self, '无法删除', '至少需要保留 1 个账号槽位。')
            return
        reply = QMessageBox.question(
            self,
            '删除账号槽位',
            f'确定从工作台移除“{a["name"]}”吗？\n（本地历史数据目录会保留在 Data/profiles 下，不会误删文件。）',
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.accounts = [item for item in self.accounts if item['id'] != a['id']]
            self.save()
            self.refresh()
            self.status.setText(f'已移除账号槽位：{a["name"]}。')

    def edit_node(self):
        a = self.selected()
        if not a or not self.editable(a):
            return
        d = NodeEditor(self, a)
        if d.exec() == QDialog.Accepted:
            try:
                record = d.record
                nodes = [record if n['id'] == record['id'] else n for n in d.nodes]
                if not any(n['id'] == record['id'] for n in nodes):
                    nodes.append(record)
                updated = {
                    **a,
                    'nodes': nodes,
                    'active_node_id': record['id'],
                    'node_name': record['name'],
                    **{key: record[key] for key in ('node_cipher', 'node_type', 'interface')},
                }
                accounts = [updated if item['id'] == a['id'] else item for item in self.accounts]
                atomic_json(self.file, {'version': 1, 'accounts': accounts})
                self.accounts = accounts
            except Exception:
                QMessageBox.warning(self, '保存失败', '无法保存节点列表，原节点未更换。')
                return
            self.refresh()
            note_suffix = ('（' + '；'.join(d.correction_notes) + '）') if d.correction_notes else ''
            self.status.setText(a['name'] + '：已选用 ' + record['name'] + note_suffix + '，可点击“检测出口”。')

    def open_folder(self):
        a = self.selected()
        if not a:
            return
        folder = self.profile(a)
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == 'win32':
            os.startfile(folder)
        else:
            self.status.setText(f'账号目录：{folder}')

    def do_async(self, a, action):
        if a['id'] in self.pending:
            return
        self.pending.add(a['id'])
        self.refresh()

        def worker():
            try:
                self.events.put((a['id'], True, action()))
            except Exception as e:
                try:
                    log_dir = self.root / 'logs'
                    log_dir.mkdir(exist_ok=True)
                    with (log_dir / 'manager-errors.log').open('a', encoding='utf-8') as f:
                        f.write(
                            f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] Async action failed ({type(e).__name__}):\n"
                        )
                        traceback.print_exception(type(e), e, e.__traceback__, file=f)
                except OSError:
                    pass
                self.events.put((a['id'], False, describe_failure(e)))

        threading.Thread(target=worker, daemon=True).start()

    def node(self, a):
        if not a.get('node_cipher'):
            raise RuntimeError('请先为此账号保存一个节点。')
        try:
            node = parse_node(unseal(a['node_cipher']))
            require_remote_node(node)
            return node
        except ValueError:
            raise
        except Exception:
            raise RuntimeError('无法读取节点：需要用保存它的同一个 Windows 用户运行。') from None

    def interface_for(self, a):
        available = physical_interfaces()
        name = a.get('interface')
        if not name or name not in available:
            raise RuntimeError('账号绑定的真实网卡不可用，请重新保存节点并选择网卡；不会切换到系统代理')
        return name

    def test_node(self):
        a = self.selected()
        if not a or not self.editable(a):
            return
        if self.core_updating:
            self.status.setText('内核更新中，请稍后检测。')
            return

        def test():
            core = self.root / ('Core/sing-box.exe' if sys.platform == 'win32' else 'Core/sing-box')
            if not core.is_file():
                raise RuntimeError('未找到 Core/sing-box.exe，请确保已完整解压压缩包。')
            runtime = NodeRuntime(core, self.profile(a), self.node(a), self.interface_for(a))
            endpoints = (
                ('https://api.ipify.org?format=json', True),
                ('https://api64.ipify.org?format=json', True),
                ('https://ifconfig.me/ip', False),
                ('https://icanhazip.com', False),
            )
            try:
                runtime.start()
                from curl_cffi import CurlOpt, requests as curl_requests

                s = curl_requests.Session(trust_env=False, curl_options={CurlOpt.NOPROXY: b''})
                last_err = None
                try:
                    for url, is_json in endpoints:
                        try:
                            r = s.get(
                                url,
                                proxies={'http': runtime.http_url, 'https': runtime.http_url},
                                timeout=12,
                            )
                            r.raise_for_status()
                            raw_ip = r.json()['ip'] if is_json else r.text.strip()
                            ip = str(ipaddress.ip_address(raw_ip))
                            return (
                                'test',
                                a['name'] + ' 节点出口 IP：' + ip + '（仅证明此检测请求；不等于 TikTok 实播验证）',
                            )
                        except Exception as exc:
                            last_err = exc
                            continue
                finally:
                    s.close()
                diag = runtime.diagnose_log()
                base_msg = describe_failure(last_err) if last_err is not None else '节点出口检测失败。'
                if diag:
                    raise RuntimeError(f'{base_msg} 节点日志诊断：{diag}')
                if last_err is not None:
                    raise last_err
                raise RuntimeError('节点出口检测失败。')
            finally:
                runtime.stop()

        self.do_async(a, test)
        self.status.setText('正在通过所选节点检测出口 IP（自动多源检测）…')

    def launch(self):
        a = self.selected()
        if a:
            self.open_account(a)

    def open_account(self, a):
        if self.core_updating or self.self_update_in_flight:
            self.status.setText('更新进行中，请稍后打开账号。')
            return
        aid = a['id']
        if aid in self.running or aid in self.pending:
            self.status.setText(f'{a["name"]} 的直播窗口已经在运行中。')
            return
        if not a.get('node_cipher'):
            self.showNormal()
            self.status.setText(a['name'] + '：请先点击“节点管理”保存独立节点。')
            return
        account_index = self.accounts.index(a)

        def start():
            node = self.node(a)
            profile = self.profile(a)
            profile.mkdir(parents=True, exist_ok=True)
            clear_worker_status(profile)
            config = profile / 'config.json'
            if not config.exists():
                atomic_json(
                    config,
                    {
                        'device_type': 'pc',
                        'priority_region': '',
                        'suppress_donation_reminder': True,
                    },
                )
            from Libs.local_security import reveal_config

            own = reveal_config(json.loads(config.read_text(encoding='utf-8')))
            for other in self.accounts:
                if other['id'] == a['id']:
                    continue
                other_config = self.profile(other) / 'config.json'
                if not other_config.exists():
                    continue
                record = reveal_config(json.loads(other_config.read_text(encoding='utf-8')))
                for kind in ('pc', 'mobile'):
                    left = own.get('devices', {}).get(kind, {})
                    right = record.get('devices', {}).get(kind, {})
                    if left.get('device_id') and str(left['device_id']) == str(right.get('device_id', '')):
                        raise RuntimeError('检测到账号目录共用了设备 ID，请检查设备资料；不会自动轮换设备。')
            core = self.root / ('Core/sing-box.exe' if sys.platform == 'win32' else 'Core/sing-box')
            if not core.is_file():
                raise RuntimeError('未找到 Core/sing-box.exe，请确保已完整解压压缩包。')
            runtime = NodeRuntime(core, profile, node, self.interface_for(a))
            child = None
            job = None
            try:
                runtime.start()
                env = dict(os.environ)
                env.update(
                    TK_SHARED_CONFIG=str(self.data / 'shared-api.json'),
                    TK_SMART_CONFIG=str(self.smart_settings_file),
                    TK_PROFILE_DIR=str(profile),
                    TK_ACCOUNT_PROXY=runtime.http_url,
                    TK_ACCOUNT_NAME=a['name'],
                    TK_RTMP_BASE=str(self.rtmp_port_for(account_index)),
                    TK_SUPPRESS_WORKER_UPDATE='1',
                    TIKTOK_SIGNER_MODE='api',
                )
                cache = profile / 'cache'
                cache.mkdir(exist_ok=True)
                env['TEMP'] = str(cache)
                env['TMP'] = str(cache)
                for key in list(env):
                    if key.lower() in (
                        'http_proxy',
                        'https_proxy',
                        'all_proxy',
                        'no_proxy',
                        'rapidapi_key',
                        'signer_api_url',
                        'tiktok_signer_api_url',
                    ):
                        env.pop(key, None)
                command = (
                    [current_executable_path(), '--account-worker']
                    if _is_frozen()
                    else [sys.executable, str(self.root / 'Launcher.py'), '--account-worker']
                )
                child = subprocess.Popen(
                    command,
                    cwd=str(profile),
                    env=env,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                )
                job = make_job(child, runtime.process)
                return ('launched', child, runtime, job)
            except Exception:
                if child and child.poll() is None:
                    child.terminate()
                    child.wait(5)
                if job:
                    job.Close()
                runtime.stop()
                raise

        self.do_async(a, start)
        self.status.setText('正在准备 ' + a['name'] + ' 的独立节点与直播窗口…')

    def _poll_worker_telemetry(self):
        changed = False
        by_id = {a['id']: a for a in self.accounts}
        for aid in list(self.running):
            account = by_id.get(aid)
            if not account:
                continue
            status = read_worker_status(self.profile(account))
            if status is None:
                continue
            prev = self.telemetry.get(aid)
            if status != prev:
                self.telemetry[aid] = status
                changed = True
            event = status.get('alert_event')
            if isinstance(event, dict):
                seq = int(event.get('seq', 0) or 0)
                if seq > self._handled_alert_seq.get(aid, 0):
                    self._handled_alert_seq[aid] = seq
                    dispatch_alert(
                        self.smart_settings,
                        str(event.get('title') or f'【告警】{account["name"]}'),
                        str(event.get('body') or ''),
                        voice_text=str(event.get('voice') or ''),
                    )
        return changed

    def tick(self):
        changed = False
        while True:
            try:
                aid, ok, result = self.events.get_nowait()
            except queue.Empty:
                break
            self.pending.discard(aid)
            changed = True
            if not ok:
                self.status.setText('未完成：' + result)
                continue
            kind = result[0]
            if kind == 'launched':
                self.running[aid] = (result[1], result[2], result[3])
                self._handled_alert_seq[aid] = 0
                self.status.setText('直播窗口已打开。请在其中登录账号；尚未自动开播。')
            elif kind == 'app_update':
                self._handle_app_update_result(result[1], result[2])
            elif kind == 'update_progress':
                self.status.setText(result[1])
            elif kind == 'update_ready':
                self.self_update_in_flight = False
                self.status.setText(f'新版本 v{result[1]} 已就绪，正在重启完成更新…')
                self.timer.stop()
                self.update_timer.stop()
                QTimer.singleShot(150, lambda: (self.accept(), QApplication.instance().quit()))
                threading.Timer(2.0, lambda: os._exit(0)).start()
            elif kind == 'update_failed':
                self.self_update_in_flight = False
                self.status.setText('自动更新失败：' + result[1])
                QMessageBox.warning(self, '自动更新失败', result[1])
            else:
                if kind == 'core':
                    self.core_updating = False
                self.status.setText(result[1])

        by_id = {a['id']: a for a in self.accounts}
        for aid, (process, runtime, job) in list(self.running.items()):
            if process.poll() is not None:
                cleanup_error = False
                try:
                    if job is not None:
                        job.Close()
                except Exception:
                    cleanup_error = True
                try:
                    runtime.stop()
                except Exception:
                    cleanup_error = True
                if runtime.process is None or runtime.process.poll() is not None:
                    del self.running[aid]
                    self.telemetry.pop(aid, None)
                    self._handled_alert_seq.pop(aid, None)
                    if aid in by_id:
                        clear_worker_status(self.profile(by_id[aid]))
                    changed = True
                self.status.setText(
                    '账号窗口已关闭，其节点和子进程已停止。'
                    if not cleanup_error
                    else '账号窗口已关闭，清理时遇到错误。若节点仍在运行，中控将继续尝试清理。'
                )
            elif runtime.process is not None and runtime.process.poll() is not None:
                acct_name = by_id[aid]['name'] if aid in by_id else '账号'
                self.status.setText(f'{acct_name} 节点已停止：该账号连接会失败，不会自动直连。请先结束直播并关闭对应窗口后重试。')
                if not getattr(runtime, '_drop_alerted', False):
                    runtime._drop_alerted = True
                    dispatch_alert(
                        self.smart_settings,
                        f'【节点掉线】{acct_name}',
                        '专属节点进程已停止，程序已阻止直连，请检查线路后重启窗口。',
                        voice_text=f'{acct_name}代理节点已掉线，请立即检查',
                    )

        if self._poll_worker_telemetry():
            changed = True
        if changed:
            self.refresh()

    def closeEvent(self, event):
        if self.running or self.pending or self.core_updating or self.self_update_in_flight:
            QMessageBox.information(
                self,
                '账号仍在使用',
                '请先正常关闭所有账号的直播窗口，并等待正在执行的操作完成，再退出工作台。',
            )
            event.ignore()
            return
        self.timer.stop()
        self.update_timer.stop()
        event.accept()


def run():
    set_windows_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName('通道直播')
    app.setWindowIcon(_app_icon())
    from Libs.gui_collection import install_gui_collector

    collector = install_gui_collector(app)
    configure_fluent_theme()
    lock = QLockFile(str(base_dir() / 'manager.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, '通道直播已打开', '请切换到已经打开的「通道直播」窗口。')
        return 0
    window = Manager()
    window.show()
    result = app.exec()
    from shiboken6 import delete

    delete(window)
    collector.stop()
    return result


def smoke():
    global base_dir
    actual = base_dir()
    fixture = actual / 'cache/manager-smoke'
    fixture.mkdir(parents=True, exist_ok=True)
    orig_base_dir = base_dir
    base_dir = lambda: fixture
    try:
        app = QApplication.instance() or QApplication([])
        from Libs.gui_collection import install_gui_collector

        collector = install_gui_collector(app)
        configure_fluent_theme()
        w = Manager(enable_auto_update=False)
        w.show()
        app.processEvents()
        assert len(w.accounts) >= 2
        assert not w.running
        w.grab().save(str(actual / 'cache/manager-preview.png'))
        QTimer.singleShot(100, w.close)
        result = app.exec()
        from shiboken6 import delete

        delete(w)
        collector.stop()
        return result
    finally:
        base_dir = orig_base_dir


def describe_failure(error):
    import requests

    if isinstance(error, (ValueError, RuntimeError)):
        return str(error)
    if type(error).__module__.startswith('curl_cffi'):
        code = getattr(error, 'code', None)
        if code == 35:
            return '节点 TLS 握手中断（代码 35），常见原因：自建节点缺少 insecure=1、Hysteria2 UDP 被拦截或节点不可用，未改用直连。'
        if code == 77:
            return 'SSL 根证书文件读取失败（代码 77），请确保证书路径无特殊字符或升级至最新版。'
        if code == 60:
            return '节点出口 HTTPS 证书校验失败，请检查证书环境。'
        if code == 28:
            return '节点出口检测超时，请检查线路或稍后重试。'
        if code in (5, 6):
            return '节点或检测服务域名解析失败。'
        if code in (7, 56, 97):
            return '本账号节点未能建立连接，请检查节点参数和线路。'
        return '节点出口请求失败（网络代码 ' + str(code) + '），未改用直连。'
    if isinstance(error, requests.exceptions.SSLError):
        return '节点检测的 HTTPS 证书校验失败，请检查电脑时间与证书环境；未跳过证书验证。'
    if isinstance(error, requests.exceptions.ProxyError):
        return '账号本地代理连接失败或节点隧道未建立，请重新检测。'
    if isinstance(error, requests.exceptions.ConnectTimeout):
        return '连接检测服务超时，请检查节点线路后重试。'
    if isinstance(error, requests.exceptions.ReadTimeout):
        return '节点连接已发起，但出口检测响应超时，请稍后重试。'
    if isinstance(error, requests.exceptions.ConnectionError):
        return '节点连接中断，或远端未能完成连接。'
    if isinstance(error, requests.exceptions.HTTPError):
        return '出口检测服务返回 HTTP ' + str(getattr(error.response, 'status_code', '未知')) + '，不据此认定 TikTok 无法连接。'
    if isinstance(error, subprocess.TimeoutExpired):
        return '读取网卡或启动节点超时，请稍后重试。'
    if isinstance(error, FileNotFoundError):
        missing = getattr(error, 'filename', None)
        name = Path(str(missing)).name if missing else ''
        if name:
            return f'找不到所需程序或文件：{name}；请确认安装包完整未被杀毒软件拦截。'
        return '找不到所需程序或文件，请确认安装包完整未被杀毒软件拦截。'
    if isinstance(error, PermissionError):
        return '程序目录或网卡读取权限不足，请检查目录权限。'
    return '本地检测程序错误：' + type(error).__name__ + '；请保留日志以便修复。'


def check_saved_node():
    from curl_cffi import CurlOpt, requests as curl_requests

    root = base_dir()
    out = root / 'logs'
    out.mkdir(exist_ok=True)
    result = {'success': False, 'stage': 'load', 'error_type': '', 'message': ''}
    runtime = None
    node = {}
    try:
        account = next(
            a
            for a in json.loads((root / 'Data/accounts.json').read_text(encoding='utf-8'))['accounts']
            if a.get('node_cipher')
        )
        node = parse_node(unseal(account['node_cipher']))
        require_remote_node(node)
        result['stage'] = 'interface'
        if account.get('interface') not in physical_interfaces():
            raise RuntimeError('账号绑定的真实网卡不可用')
        core = root / ('Core/sing-box.exe' if sys.platform == 'win32' else 'Core/sing-box')
        runtime = NodeRuntime(core, root / 'cache/node-check', node, account['interface'])
        result['stage'] = 'start'
        runtime.start()
        result['stage'] = 'https'
        session = curl_requests.Session(trust_env=False, curl_options={CurlOpt.NOPROXY: b''})
        try:
            response = session.get(
                'https://api.ipify.org?format=json',
                proxies={'http': runtime.http_url, 'https': runtime.http_url},
                timeout=15,
            )
            response.raise_for_status()
            ipaddress.ip_address(response.json()['ip'])
        finally:
            session.close()
        result.update(success=True, stage='complete', message='本机已保存节点出口检测成功')
    except Exception as e:
        text = str(e)
        for secret in [
            node.get('server', ''),
            node.get('password', ''),
            node.get('obfs', {}).get('password', ''),
            runtime.password if runtime else '',
        ]:
            if secret:
                text = text.replace(secret, '[redacted]')
        result.update(
            error_type=type(e).__name__,
            message=describe_failure(e),
            diagnostic=text[:1600],
        )
    finally:
        if runtime:
            runtime.stop()
    atomic_json(out / 'node-check-result.json', result)
    return 0 if result['success'] else 1
