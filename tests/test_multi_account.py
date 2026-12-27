"""Offline tests for the Multi-Account Workbench, node parsing, shared API key, and isolation."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import account_manager
import account_nodes
from Libs import app_paths, ffmpeg_sei_proxy, local_security


class MultiAccountTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_parse_supported_node_schemes_and_reject_loopback(self):
        socks = account_nodes.parse_node('socks5://user:pass@203.0.113.10:1080')
        self.assertEqual(socks['type'], 'socks')
        self.assertEqual(socks['server'], '203.0.113.10')
        self.assertEqual(socks['server_port'], 1080)
        account_nodes.require_remote_node(socks)

        vless = account_nodes.parse_node(
            'vless://11111111-1111-1111-1111-111111111111@example.com:443?security=tls&sni=example.com&type=ws&path=/ws'
        )
        self.assertEqual(vless['type'], 'vless')
        self.assertTrue(vless['tls']['enabled'])
        self.assertEqual(vless['transport']['type'], 'ws')

        for bad in ('socks5://127.0.0.1:1080', 'http://localhost:7890', 'socks5://198.18.0.1:1080'):
            parsed = account_nodes.parse_node(bad)
            with self.assertRaises(ValueError):
                account_nodes.require_remote_node(parsed)

    def test_shared_api_key_overrides_per_account_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / 'profile1'
            profile.mkdir()
            shared = root / 'shared-api.json'
            local_security.save_record(shared, {'rapidapi_key': 'shared-key-123'})
            (profile / 'config.json').write_text(
                json.dumps(local_security.protect_config({'rapidapi_key': 'local-key-999', 'devices': {'pc': {'device_id': '1'}}})),
                encoding='utf-8',
            )
            with patch.dict(os.environ, {'TK_PROFILE_DIR': str(profile), 'TK_SHARED_CONFIG': str(shared)}):
                self.assertEqual(Path(app_paths.user_data_dir()).resolve(), profile.resolve())
                cfg = app_paths.read_signer_config()
                self.assertEqual(cfg['rapidapi_key'], 'shared-key-123')
                self.assertEqual(cfg['devices']['pc']['device_id'], '1')

    def test_workbench_manager_renders_cards_and_3day_update_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(account_manager, 'base_dir', return_value=root):
                mgr = account_manager.Manager(enable_auto_update=False)
                try:
                    self.assertEqual(len(mgr.accounts), 2)
                    self.assertEqual(mgr.rtmp_port_for(0), 19350)
                    self.assertEqual(mgr.rtmp_port_for(1), 19450)
                    self.assertFalse(mgr.has_shared_api())
                    local_security.save_record(root / 'Data/shared-api.json', {'rapidapi_key': 'shared-xyz'})
                    self.assertTrue(mgr.has_shared_api())

                    now = 1_700_000_000.0
                    mgr.last_update_check_ts = now - (2 * 24 * 3600)
                    self.assertFalse(mgr.is_app_update_due(now=now))
                    mgr.last_update_check_ts = now - (3 * 24 * 3600 + 1)
                    self.assertTrue(mgr.is_app_update_due(now=now))
                finally:
                    mgr.close()

    def test_ffmpeg_push_cmd_routes_via_tunnel_in_profile_mode(self):
        with patch.dict(
            os.environ,
            {
                'TK_PROFILE_DIR': '/tmp/fake-profile',
                'TK_ACCOUNT_PROXY': 'http://u:p@127.0.0.1:45678',
            },
        ):
            cmd = ffmpeg_sei_proxy.ffmpeg_push_cmd(
                'ffmpeg',
                'rtmps://push.example.com/live/streamkey',
                startup_metadata='abc123',
            )
            self.assertIn('-rtmp_tcurl', cmd)
            self.assertIn('rtmps://push.example.com/live', cmd)
            self.assertIn('-metadata', cmd)
            self.assertIn('signResult=abc123', cmd)
            self.assertTrue(cmd[-1].startswith('rtmp://127.0.0.1:'))

    def test_hysteria2_insecure_variants_and_singbox_diagnostics(self):
        for query in ('insecure=1', 'allowInsecure=true', 'allow_insecure=1', 'skip-cert-verify=true'):
            parsed = account_nodes.parse_node(f'hysteria2://secret@example.com:443?sni=example.com&{query}')
            self.assertEqual(parsed['type'], 'hysteria2')
            self.assertTrue(parsed['tls'].get('insecure'))

        cert_hint = account_nodes.diagnose_singbox_log(
            'ERROR outbound/hysteria2: x509: certificate signed by unknown authority',
            node={'type': 'hysteria2'},
        )
        self.assertIn('insecure=1', cert_hint)

        udp_hint = account_nodes.diagnose_singbox_log(
            'WARN outbound/hysteria2: timeout: no recent network activity',
            node={'type': 'hysteria2'},
        )
        self.assertIn('UDP', udp_hint)

        redacted = account_nodes.diagnose_singbox_log(
            'ERROR dial secret-host.example:443 failed with mypass123',
            secrets_to_redact=('secret-host.example', 'mypass123'),
        )
        self.assertNotIn('secret-host.example', redacted)
        self.assertNotIn('mypass123', redacted)

        # Auto-correction for pinSHA256 + mixed ALPN + #remark extraction
        hy2_link = (
            'hysteria2://pass@203.0.113.5:31720?security=tls'
            '&pinSHA256=abcdef123456&sni=www.example.com'
            '&alpn=h3,h2,http/1.1&obfs=salamander&obfs-password=obfspwd#MyNode-01'
        )
        node, notes = account_nodes.parse_node_with_notes(hy2_link)
        self.assertTrue(node['tls'].get('insecure'))
        self.assertEqual(node['tls'].get('alpn'), ['h3'])
        self.assertEqual(node['obfs']['password'], 'obfspwd')
        self.assertTrue(any('pinSHA256' in n for n in notes))
        self.assertEqual(account_nodes.extract_node_name(hy2_link), 'MyNode-01')


if __name__ == '__main__':
    unittest.main()
