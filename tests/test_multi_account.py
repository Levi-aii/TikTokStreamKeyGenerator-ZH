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

    def test_nuitka_executable_resolution_and_file_not_found_message(self):
        import sys
        from unittest import mock
        import account_manager
        from Libs import app_paths

        with tempfile.TemporaryDirectory() as tmp:
            real_exe = Path(tmp) / 'TiktokStreamKeyGenerator.exe'
            real_exe.write_bytes(b'MZ')
            fake_py = Path(tmp) / 'python.exe'
            with mock.patch.object(app_paths, 'is_frozen_build', return_value=True), \
                 mock.patch.object(sys, 'executable', str(fake_py)), \
                 mock.patch.object(sys, 'argv', [str(real_exe)]):
                # On non-Windows or when GetModuleFileNameW is bypassed, sys.argv[0] resolves to the real exe
                resolved = Path(app_paths.current_executable_path()).resolve()
                if sys.platform != 'win32':
                    self.assertEqual(resolved, real_exe.resolve())
                else:
                    self.assertTrue(resolved.is_file())

        msg = account_manager.describe_failure(FileNotFoundError(2, 'No such file', '/tmp/missing-bin.exe'))
        self.assertIn('missing-bin.exe', msg)
        self.assertNotIn('FileNotFoundError', msg)

    def test_mobile_registration_falls_back_across_hosts_on_empty_json(self):
        import json
        from unittest import mock
        from Libs import mobile_device_gen

        tried_hosts = []

        def fake_register(candidate, *, session=None, timeout=25):
            host = candidate['registration_options']['host']
            tried_hosts.append(host)
            if host == mobile_device_gen.REGISTRATION_HOSTS[0]:
                raise json.JSONDecodeError('Expecting value', '', 0)
            result = dict(candidate)
            result['device_id'] = '7123456789012345678'
            result['install_id'] = '7987654321098765432'
            return result

        with mock.patch.object(mobile_device_gen, 'register_mobile_device', side_effect=fake_register):
            did, iid = mobile_device_gen.register_mobile_device_identifiers()
        self.assertEqual((did, iid), ('7123456789012345678', '7987654321098765432'))
        self.assertEqual(tried_hosts, [mobile_device_gen.REGISTRATION_HOSTS[0], mobile_device_gen.REGISTRATION_HOSTS[1]])

    def test_mobile_registration_follows_tiktok_regional_redirects(self):
        from unittest import mock
        from Libs import mobile_device_gen

        redirect_resp = mock.Mock(
            status_code=307,
            headers={'Location': 'https://log16-normal-useast5.tiktokv.us/service/2/device_register/?aid=1233'},
        )
        ok_resp = mock.Mock(
            status_code=200,
            headers={},
            json=mock.Mock(return_value={'device_id_str': '7111111111111111111', 'install_id_str': '7222222222222222222'}),
        )
        client = mock.Mock()
        client.post.side_effect = [redirect_resp, ok_resp]
        did, iid = mobile_device_gen.register_mobile_device_identifiers(session=client)
        self.assertEqual((did, iid), ('7111111111111111111', '7222222222222222222'))
        self.assertEqual(client.post.call_count, 2)
        self.assertIn('log16-normal-useast5.tiktokv.us', client.post.call_args_list[1].args[0])

        bad_redirect = mock.Mock(
            status_code=302,
            headers={'Location': 'https://evil.example.com/service/2/device_register/'},
        )
        bad_client = mock.Mock()
        bad_client.post.return_value = bad_redirect
        with self.assertRaises(ValueError):
            mobile_device_gen.register_mobile_device_identifiers(session=bad_client)


if __name__ == '__main__':
    unittest.main()
