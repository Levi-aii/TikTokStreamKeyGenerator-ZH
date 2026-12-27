"""Offline tests for v3.4.0 smart features: TTS/Webhook alerts, telemetry & group stop, OBS bridge, and in-app self-updater."""
import hashlib
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import account_manager
from Libs import account_telemetry, obs_bridge, self_updater, smart_alerts
from Updater import VersionChecker


class SmartFeaturesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_smart_alert_settings_and_webhook_payloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'smart-settings.json'
            saved = smart_alerts.save_smart_settings(
                cfg_path,
                {
                    'tts_enabled': True,
                    'webhook_enabled': True,
                    'webhook_url': 'https://open.feishu.cn/open-apis/bot/v2/hook/abc',
                    'auto_stop_on_violation_threshold': 2,
                    'auto_stop_on_severe_violation': True,
                },
            )
            self.assertTrue(saved['tts_enabled'])
            self.assertEqual(saved['auto_stop_on_violation_threshold'], 2)
            self.assertTrue(saved['auto_stop_on_severe_violation'])

            _, feishu_body = smart_alerts.build_webhook_request(
                'https://open.feishu.cn/open-apis/bot/v2/hook/abc', '标题', '内容'
            )
            self.assertEqual(feishu_body['msg_type'], 'text')

            _, dd_body = smart_alerts.build_webhook_request(
                'https://oapi.dingtalk.com/robot/send?access_token=1', '标题', '内容'
            )
            self.assertEqual(dd_body['msgtype'], 'text')

            _, bark_body = smart_alerts.build_webhook_request(
                'https://api.day.app/token', '标题', '内容'
            )
            self.assertEqual(bark_body['title'], '标题')

            self.assertTrue(smart_alerts.is_severe_violation_text('检测到严重封禁风险'))
            self.assertFalse(smart_alerts.is_severe_violation_text('轻微背景音乐提示'))

    def test_worker_telemetry_and_group_stop_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(account_manager, 'base_dir', return_value=root):
                mgr = account_manager.Manager(enable_auto_update=False)
                try:
                    acct = mgr.accounts[0]
                    prof = mgr.profile(acct)
                    prof.mkdir(parents=True, exist_ok=True)

                    account_telemetry.write_worker_status(
                        prof,
                        {
                            'is_live': True,
                            'account_username': '@anchor1',
                            'countdown_text': '距定时结束 01:00:00',
                            'active_violation_count': 1,
                            'obs_enabled': True,
                            'rapidapi_remaining': 4200,
                            'rapidapi_limit': 5000,
                            'alert_seq': 1,
                            'alert_event': {'seq': 1, 'title': 't', 'body': 'b', 'voice': 'v'},
                        },
                    )
                    # Simulate running account in workbench
                    mgr.running[acct['id']] = (None, None, None)
                    with patch.object(account_manager, 'dispatch_alert') as mock_dispatch:
                        changed = mgr._poll_worker_telemetry()
                        self.assertTrue(changed)
                        mock_dispatch.assert_called_once()
                    mgr.render_cards()
                    self.assertIn('正在直播：1 个', mgr.overview.text())
                    self.assertIn('活跃违规：1 条', mgr.overview.text())
                    self.assertIn('4200 / 5000', mgr.overview.text())

                    # Group stop command signaling
                    account_telemetry.send_stop_live_command(prof)
                    self.assertTrue(account_telemetry.consume_stop_live_command(prof))
                    self.assertFalse(account_telemetry.consume_stop_live_command(prof))
                finally:
                    mgr.running.clear()
                    mgr.close()

    def test_obs_auth_hash_and_bridge_requests(self):
        # Standard OBS WebSocket v5 SHA-256 auth derivation
        token = obs_bridge._obs_auth_response('supersecretpassword', 'salt123', 'challenge456')
        self.assertIsInstance(token, str)
        self.assertEqual(len(token), 44)  # base64 of 32-byte SHA-256 digest

        bridge = obs_bridge.ObsBridge('127.0.0.1', 4455, 'pwd')
        with patch.object(
            bridge,
            '_call_batch',
            side_effect=[
                [{'obsVersion': '30.2.0', 'obsWebSocketVersion': '5.5.0'}],
                [{}, {'outputActive': False}],
                [{}],
                [{'outputActive': True}],
                [{}],
            ],
        ):
            ok, msg = bridge.test_connection()
            self.assertTrue(ok)
            self.assertIn('30.2.0', msg)

            ok2, msg2 = bridge.configure_and_start_stream('rtmp://127.0.0.1:19350/live', 'obs', auto_start=True)
            self.assertTrue(ok2)
            self.assertIn('启动 OBS 推流', msg2)

            ok3, msg3 = bridge.stop_stream()
            self.assertTrue(ok3)
            self.assertIn('停止 OBS 推流', msg3)

    def test_self_updater_stages_zip_and_preserves_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zip_path = root / 'release.zip'
            with zipfile.ZipFile(zip_path, 'w') as zf:
                zf.writestr('TiktokStreamKeyGenerator.exe', b'new-exe')
                zf.writestr('Core/sing-box.exe', b'new-sb')

            staged = self_updater.stage_update_zip(zip_path, root / 'staged')
            self.assertTrue((staged / 'TiktokStreamKeyGenerator.exe').is_file())

            script = self_updater.build_windows_update_powershell(
                root / '通道直播', staged, 'TiktokStreamKeyGenerator.exe', 9999
            )
            self.assertIn('/MIR /R:8 /W:1', script)
            self.assertIn('/XD $xdData $xdLogs $xdCache', script)
            self.assertIn('/XF config.json cookies.json manager.lock', script)
            self.assertIn('self-update.log', script)
            self.assertIn('通道直播', script)
            self.assertIn('Stop-Process -Id $targetPid -Force', script)

            # Verify Updater asset selector picks Windows Release zip
            picked = VersionChecker._pick_windows_zip_asset(
                {
                    'assets': [
                        {'name': 'TiktokStreamKeyGenerator-Release-linux-x86_64-3.4.0.zip'},
                        {
                            'name': 'TiktokStreamKeyGenerator-Release-win-x86_64-3.4.0-unsigned.zip',
                            'browser_download_url': 'https://example.com/win.zip',
                            'size': 123,
                            'digest': 'sha256:' + hashlib.sha256(b'x').hexdigest(),
                        },
                    ]
                }
            )
            self.assertEqual(picked['browser_download_url'], 'https://example.com/win.zip')

    def test_desktop_shortcut_script_and_installer_branding(self):
        from Libs import desktop_integration
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / 'TiktokStreamKeyGenerator.exe'
            exe.write_bytes(b'exe')
            ico = root / 'app-icon.ico'
            ico.write_bytes(b'ico')
            ps = desktop_integration.build_shortcut_powershell(
                exe, shortcut_name='通道直播', icon_path=ico, include_start_menu=True
            )
            self.assertIn("通道直播.lnk", ps)
            self.assertIn("GetFolderPath('Desktop')", ps)
            self.assertIn("GetFolderPath('Programs')", ps)
            self.assertIn("app-icon.ico,0", ps)

        iss_text = Path('installer/tongdao_live.iss').read_text(encoding='utf-8')
        self.assertIn('AppName=通道直播', iss_text)
        self.assertIn('{autodesktop}\\通道直播', iss_text)
        self.assertIn('app-icon.ico', iss_text)

    def test_ensure_ascii_ca_bundle_handles_chinese_path(self):
        import os
        from Libs import desktop_integration
        with tempfile.TemporaryDirectory() as tmp:
            cn_dir = Path(tmp) / '通道直播'
            cn_dir.mkdir()
            cn_ca = cn_dir / 'cacert.pem'
            cn_ca.write_bytes(b'-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n')
            ascii_fallback = Path(tmp) / 'ascii_ca'
            with patch.dict(os.environ, {}, clear=False):
                resolved = desktop_integration.ensure_ascii_ca_bundle(
                    str(cn_ca), fallback_dir=ascii_fallback
                )
                self.assertTrue(resolved.isascii())
                self.assertTrue(Path(resolved).is_file())
                self.assertEqual(os.environ.get('CURL_CA_BUNDLE'), resolved)
                self.assertEqual(os.environ.get('SSL_CERT_FILE'), resolved)


if __name__ == '__main__':
    unittest.main()
