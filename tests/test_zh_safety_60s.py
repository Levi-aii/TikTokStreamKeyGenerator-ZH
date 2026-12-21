"""Tests for Chinese localization, 60-second safety-only polling, and scheduled stream end time."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication, QDateTime, QEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from tests import test_client_modes as base
from tests.gui_helpers import drive_workflow

gui = base.gui


class ChineseSafetyAndScheduleTests(unittest.TestCase):
    setUpClass = classmethod(base.ModeTests.setUpClass.__func__)
    setUp = base.ModeTests.setUp

    def window(self):
        with patch.object(gui.StreamKeyGeneratorWindow, 'ensure_device_identifiers', return_value=True), \
                patch.object(gui.StreamKeyGeneratorWindow, 'get_cookie_file_status', return_value=(False, 'No cookies')):
            w = gui.StreamKeyGeneratorWindow()
        def dispose():
            w.close()
            w.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.addCleanup(dispose)
        return w

    def test_feature_flags_and_two_view_chinese_workspace(self):
        self.assertFalse(gui.ENABLE_STUDIO_STATS_POLLING)
        self.assertFalse(gui.ENABLE_ONLINE_AUDIENCE_POLLING)
        self.assertFalse(gui.ENABLE_SAFETY_DETAIL_POLLING)
        self.assertFalse(gui.ENABLE_LIVE_CHAT_CLIENT)
        self.assertFalse(gui.ENABLE_DONATION_REMINDER)
        self.assertTrue(gui.ENABLE_STARTUP_UPDATE_CHECK)
        self.assertEqual(gui.UPDATE_CHECK_INTERVAL_DAYS, 3)
        self.assertEqual(gui.UPDATE_CHECK_INTERVAL_SECONDS, 3 * 24 * 3600)
        self.assertEqual(gui.SAFETY_POLL_INTERVAL_SECONDS, 60)
        self.assertEqual(gui.UNFOCUSED_VIOLATION_POLL_SECONDS, 60)

        w = self.window()
        self.assertIn('中文精简安全版', w.windowTitle())
        self.assertEqual(list(w.workspace_pages.keys()), ['live', 'safety'])
        self.assertEqual(w.workspace_titles, {'live': '直播', 'safety': '安全'})
        self.assertEqual(w.go_live_button.text(), '开始直播')
        self.assertEqual(w.pause_live_button.text(), '暂停')
        self.assertEqual(w.resume_live_button.text(), '恢复')
        self.assertEqual(w.end_live_button.text(), '结束直播')
        self.assertEqual(w.main_live_status.text(), '未开播')

        # Legacy English topic alias compatibility
        w.topic_combo.setCurrentText('游戏')
        self.assertEqual(w.get_selected_topic_id(), '5')
        self.assertFalse(w.game_combo.isHidden())
        w.on_topic_changed('Gaming')
        self.assertFalse(w.game_combo.isHidden())

    def test_safety_timer_stays_fixed_at_60s_regardless_of_focus_and_chat_stays_off(self):
        w = self.window()
        w.current_room_id = '100'
        with patch.object(w, 'get_cookie_file_status', return_value=(True, 'Fixture')), \
                patch.object(w, 'sync_anchor_heartbeat_timer'):
            w.set_stream_state(is_live=True)
            self.assertEqual(w.main_live_status.text(), '直播中')
            self.assertIsNone(w.chat_client)
            self.assertFalse(w.realtime_stats_timer.isActive())
            self.assertTrue(w.audience_safety_timer.isActive())
            self.assertEqual(w.audience_safety_timer.interval(), 60_000)

            w.app_in_focus = False
            w.sync_polling_focus()
            self.assertEqual(w.audience_safety_timer.interval(), 60_000)
            self.assertTrue(w.audience_safety_timer.isActive())
            self.assertFalse(w.realtime_stats_timer.isActive())

            w.app_in_focus = True
            w.sync_polling_focus()
            self.assertEqual(w.audience_safety_timer.interval(), 60_000)
            self.assertFalse(w.realtime_stats_timer.isActive())

    def test_60s_safety_polling_uses_active_only_after_initial_history_and_preserves_history(self):
        w = self.window()
        calls = []
        history_rec = {
            'violation_id_str': 'hist-1',
            'live_info': {'title': '历史场次'},
            'punish_info': {'punish_title': '历史警告', 'punish_reason': '测试原因'},
        }
        active_rec = {
            'violation_id_str': 'act-1',
            'live_info': {'title': '当前直播'},
            'punish_info': {'punish_title': '画面违规', 'punish_reason': '检测到画面异常'},
        }

        class FakeStream:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def getOnlineAudience(self, **kwargs):
                raise AssertionError('Online audience polling must remain disabled')

            def getViolationStatus(self, **kwargs):
                calls.append(kwargs)
                if kwargs.get('include_history'):
                    return {
                        'status': '正常',
                        'active_violation_count': 0,
                        'active_violation_ids': [],
                        'active_violation_summaries': [],
                        'active_violation_records': [],
                        'history_violation_records': [history_rec],
                        'history_loaded': True,
                    }
                return {
                    'status': '存在活跃违规',
                    'active_violation_count': 1,
                    'active_violation_ids': ['act-1'],
                    'active_violation_summaries': ['画面违规: 检测到画面异常'],
                    'active_violation_records': [active_rec],
                    'history_violation_records': [],
                    'history_loaded': False,
                }

        def sync_thread(*, target, daemon):
            return Mock(start=target)

        with patch.object(w, 'get_cookie_file_status', return_value=(True, 'Fixture')), \
                patch.object(w, 'stream_factory', return_value=FakeStream), \
                patch.object(gui.threading, 'Thread', side_effect=sync_thread), \
                patch.object(w, 'flash_taskbar') as flash, \
                patch.object(w, 'play_safety_alert_sound') as sound, \
                patch.object(w, 'show_safety_alert_popup') as popup:
            # First poll loads history once
            w.refresh_audience_safety(force=False)
            self.app.processEvents()
            self.assertEqual(len(calls), 1)
            self.assertFalse(calls[0]['include_details'])
            self.assertTrue(calls[0]['include_history'])
            self.assertEqual(w.violation_status_output.text(), '正常')
            self.assertEqual(w.violation_details_output.rowCount(), 1)
            flash.assert_not_called()

            # Second automatic 60s poll skips history, detects new active violation, preserves cached history
            w.refresh_audience_safety(force=False)
            self.app.processEvents()
            self.assertEqual(len(calls), 2)
            self.assertFalse(calls[1]['include_details'])
            self.assertFalse(calls[1]['include_history'])
            self.assertEqual(w.violation_status_output.text(), '存在活跃违规')
            self.assertEqual(w.violation_details_output.rowCount(), 2)
            self.assertIn('每 60 秒自动检测', w.safety_last_check_output.text())
            flash.assert_called_once()
            sound.assert_called_once()
            popup.assert_called_once()
            self.assertIn('检测到画面异常', popup.call_args.args[0])

            # Third automatic 60s poll with the same active violation ID must NOT re-alert
            w.refresh_audience_safety(force=False)
            self.app.processEvents()
            flash.assert_called_once()
            sound.assert_called_once()
            popup.assert_called_once()

            # Manual force refresh reloads history
            w.refresh_audience_safety(force=True)
            self.app.processEvents()
            self.assertTrue(calls[3]['include_history'])

    def test_safety_alert_popup_is_non_modal_and_jumps_to_safety_view(self):
        w = self.window()
        w.show()
        self.app.processEvents()
        w.show_workspace_view('live')
        w.set_workspace_view_visible('safety', False)
        w.show_safety_alert_popup('测试违规：存在敏感画面')
        self.app.processEvents()
        dialog = w._safety_alert_dialog
        self.assertIsNotNone(dialog)
        self.assertFalse(dialog.isModal())
        self.assertIn('存在敏感画面', dialog.text())
        view_btn = next(b for b in dialog.findChildren(QPushButton) if b.text() == '查看安全详情')
        view_btn.click()
        self.app.processEvents()
        self.assertIn('safety', w.visible_workspace_views)
        self.assertIs(w.workspace_stack.currentWidget(), w.workspace_pages['safety'])

    def test_scheduled_end_blocks_past_time_before_go_live(self):
        w = self.window()
        w._game_tags_loading = False
        w.games = {'1': 'Test game'}
        w.topic_combo.setCurrentText('游戏')
        w.game_combo.addItem('Test game')
        w.game_combo.setCurrentText('Test game')

        past = (datetime.now() - timedelta(minutes=10)).replace(second=0, microsecond=0)
        w.scheduled_end_checkbox.setChecked(True)
        w.scheduled_end_edit.setDateTime(QDateTime(past))

        with patch.object(w, 'show_error') as error, \
                patch.object(w, 'ensure_device_identifiers', return_value=True), \
                patch.object(w, 'ensure_rapidapi_signer', return_value=True), \
                patch.object(w, 'stream_factory') as factory:
            drive_workflow(w.generate_stream.__wrapped__(w))
        error.assert_called_once()
        self.assertIn('定时结束时间早于当前时间', error.call_args.args[0])
        factory.assert_not_called()

    def test_scheduled_end_countdown_and_auto_end_only_while_live(self):
        w = self.window()
        future = (datetime.now() + timedelta(minutes=30)).replace(second=0, microsecond=0)
        w.scheduled_end_checkbox.setChecked(True)
        w.scheduled_end_edit.setDateTime(QDateTime(future))
        self.app.processEvents()
        self.assertIn('开播后生效', w.scheduled_end_countdown_label.text())
        self.assertIn('定时结束', w.stream_options_summary.text())

        # Expired while offline must NOT trigger end_stream
        past = (datetime.now() - timedelta(minutes=1)).replace(second=0, microsecond=0)
        w.scheduled_end_edit.setDateTime(QDateTime(past))
        with patch.object(w, 'end_stream') as end_mock:
            w._on_scheduled_end_tick()
            end_mock.assert_not_called()
        self.assertIn('已过期', w.scheduled_end_countdown_label.text())

        # Live + future shows live remaining countdown
        w.is_live = True
        w.current_room_id = '100'
        w.current_stream_id = '200'
        w.scheduled_end_edit.setDateTime(QDateTime(future))
        w._on_scheduled_end_tick()
        self.assertIn('自动结束（剩余', w.scheduled_end_countdown_label.text())

        # Live + reached end time triggers auto end_stream, unchecks toggle, plays sound & shows notice
        w.scheduled_end_edit.setDateTime(QDateTime(past))
        w._scheduled_end_triggered = False
        stream = MagicMock()
        stream.__enter__.return_value = stream
        stream.endStream.return_value = True
        with patch.object(w, 'stream_factory', return_value=lambda: stream), \
                patch.object(w, 'play_safety_alert_sound') as sound, \
                patch.object(w, 'show_scheduled_end_notice') as notice, \
                patch.object(w, 'show_info') as info, \
                patch.object(w, 'show_error') as error:
            w._on_scheduled_end_tick()
            self.assertTrue(w._scheduled_end_triggered)
            deadline = datetime.now() + timedelta(seconds=3)
            while w._foreground_task is not None and datetime.now() < deadline:
                QTest.qWait(10)
            self.assertIsNone(w._foreground_task)
        stream.endStream.assert_called_once()
        self.assertFalse(w.is_live)
        self.assertFalse(w.scheduled_end_checkbox.isChecked())
        sound.assert_called_once()
        notice.assert_called_once()
        info.assert_not_called()
        error.assert_not_called()

    def test_scheduled_end_persists_future_and_auto_disables_expired_on_reload(self):
        w = self.window()
        future = (datetime.now() + timedelta(hours=3)).replace(second=0, microsecond=0)
        w.scheduled_end_checkbox.setChecked(True)
        w.scheduled_end_edit.setDateTime(QDateTime(future))
        w.save_config(show_message=False)

        reloaded = self.window()
        self.assertTrue(reloaded.scheduled_end_checkbox.isChecked())
        self.assertTrue(reloaded.scheduled_end_edit.isEnabled())
        self.assertEqual(reloaded.get_scheduled_end_datetime(), future)

        # Overwrite saved config with an expired time -> reload must auto-uncheck
        data = json.loads(Path(self.path).read_text(encoding='utf-8'))
        data['scheduled_end_enabled'] = True
        data['scheduled_end_time'] = (datetime.now() - timedelta(hours=1)).replace(second=0, microsecond=0).isoformat()
        Path(self.path).write_text(json.dumps(data), encoding='utf-8')

        expired_window = self.window()
        self.assertFalse(expired_window.scheduled_end_checkbox.isChecked())
        self.assertFalse(expired_window.scheduled_end_edit.isEnabled())

    def test_auto_update_checks_every_three_days_and_supports_manual_check(self):
        w = self.window()
        # First run (last_update_check_ts == 0) is due immediately
        self.assertTrue(w.is_update_check_due(now=1_000_000))

        # Checked 1 day ago -> not due
        w.last_update_check_ts = 1_000_000 - (1 * 24 * 3600)
        self.assertFalse(w.is_update_check_due(now=1_000_000))
        with patch.object(w, 'check_updates') as check_mock:
            w.last_update_check_ts = gui.time.time() - 3600
            self.assertFalse(w.check_updates_if_due())
            check_mock.assert_not_called()

        # Checked 3 days ago -> due
        w.last_update_check_ts = 1_000_000 - (3 * 24 * 3600)
        self.assertTrue(w.is_update_check_due(now=1_000_000))

        # Successful up_to_date check updates last_update_check_ts and persists to config.json
        w.last_update_check_ts = 0.0
        with patch.object(w, 'show_info') as info:
            w.handle_update_check({'status': 'up_to_date', 'current': '3.2.7', 'latest': '3.2.7', 'manual': False})
            info.assert_not_called()
        self.assertGreater(w.last_update_check_ts, 0.0)
        reloaded = self.window()
        self.assertGreater(reloaded.last_update_check_ts, 0.0)
        self.assertFalse(reloaded.is_update_check_due())

        # Manual up_to_date check shows info message; manual error shows error without updating timestamp
        with patch.object(w, 'show_info') as info:
            w.handle_update_check({'status': 'up_to_date', 'current': '3.2.7', 'latest': '3.2.7', 'manual': True})
            info.assert_called_once()
            self.assertIn('已是最新版本', info.call_args.args[0])

        w.last_update_check_ts = 0.0
        with patch.object(w, 'show_error') as err:
            w.handle_update_check({'status': 'error', 'current': '3.2.7', 'error': 'offline', 'manual': True})
            err.assert_called_once()
            self.assertIn('检查更新失败', err.call_args.args[0])
        self.assertEqual(w.last_update_check_ts, 0.0)


if __name__ == '__main__':
    unittest.main()
