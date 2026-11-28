import datetime as dt
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from pool_launcher import configure_pool


class PoolIsolationTests(unittest.TestCase):
    def setUp(self):
        from claude_swap import credentials, switcher, usage_store
        self.credentials, self.switcher = credentials, switcher
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.contexts = [patch.dict(os.environ), patch('pathlib.Path.home', return_value=self.home),
                         patch.object(credentials, 'CLAUDE_CODE_KEYCHAIN_SERVICE', 'Claude Code-credentials'),
                         patch.object(credentials, 'CLAUDE_CODE_MANAGED_KEYCHAIN_SERVICE', 'Claude Code'),
                         patch.object(switcher, 'CLAUDE_CODE_KEYCHAIN_SERVICE', 'Claude Code-credentials')]
        for context in self.contexts:
            context.start()
        self.contexts.append(patch.object(usage_store, 'RATE_LIMIT_TRUST_MAX_AGE_S', usage_store.RATE_LIMIT_TRUST_MAX_AGE_S))
        self.contexts[-1].start()
        self.pool = Path(configure_pool())

    def tearDown(self):
        for context in reversed(self.contexts):
            context.stop()
        self.temp.cleanup()

    def test_blocked_reading_stays_usable_until_its_five_hour_reset(self):
        from claude_swap import usage_store
        now = 1_000_000.0
        reset = dt.datetime.fromtimestamp(now + 2 * 3600, dt.timezone.utc).isoformat()
        reading = {'five_hour': {'pct': 4.0, 'resets_at': reset}}
        trusted = usage_store._rate_limited_trust_ok
        self.assertTrue(trusted(reading, 3 * 3600, now))
        self.assertFalse(trusted(reading, 3 * 3600, now + 2 * 3600))
        self.assertFalse(trusted({}, 5 * 3600, now))

    def test_only_a_trusted_blocked_reading_counts_as_fresh(self):
        from claude_swap import usage_store
        def entry(**fields):
            return usage_store.UsageEntry(**{'fetched_at': 0.0, 'last_error': None, 'trust_extended': False, **fields})
        self.assertTrue(entry(last_error='http-429', trust_extended=True).fresh(9000.0))
        self.assertFalse(entry(last_error='http-429').fresh(9000.0))
        self.assertFalse(entry(last_error='timeout', trust_extended=True).fresh(9000.0))
        self.assertFalse(entry(trust_extended=True).fresh(9000.0))
        self.assertTrue(entry().fresh(100.0))

    def store(self):
        store = object.__new__(self.credentials.CredentialStore)
        store._host = Mock(platform=self.credentials.Platform.MACOS)
        store._kc_call = Mock()
        store._use_keychain = Mock(return_value=True)
        store._read_global_config = Mock(return_value={})
        return store

    @unittest.skipIf(sys.platform == 'win32', 'macOS Keychain scoping; Windows keeps credentials in the config folder')
    def test_pool_oauth_write_targets_only_the_scoped_keychain(self):
        store = self.store()
        store._refresh_stale_credentials_file = Mock()
        store._write_oauth_credentials('fake-test-credential')
        service = store._kc_call.call_args.args[1]
        from claude_swap.session import keychain_service_name
        self.assertEqual(service, keychain_service_name(str(self.pool)))
        self.assertNotEqual(service, 'Claude Code-credentials')

    @unittest.skipIf(sys.platform == 'win32', 'macOS Keychain scoping; Windows keeps credentials in the config folder')
    def test_keychain_fallback_deletes_only_pool_item(self):
        store = self.store()
        with patch.object(self.credentials.macos_keychain, 'delete_password') as delete:
            self.assertTrue(store._delete_active_keychain_entry())
            self.assertNotEqual(delete.call_args.args[0], 'Claude Code-credentials')
            self.assertEqual(delete.call_args.args[0], self.credentials.CLAUDE_CODE_KEYCHAIN_SERVICE)

    @unittest.skipIf(sys.platform == 'win32', 'macOS Keychain scoping; Windows keeps credentials in the config folder')
    def test_oauth_activation_does_not_clear_default_api_key(self):
        store = self.store()
        with patch.object(self.credentials.macos_keychain, 'delete_password') as delete:
            store._clear_managed_key()
            self.assertNotEqual(delete.call_args.args[0], 'Claude Code')

    @unittest.skipIf(sys.platform == 'win32', 'macOS Keychain scoping; Windows keeps credentials in the config folder')
    def test_plaintext_fallback_leaves_default_credentials_untouched(self):
        default = self.home / '.claude/.credentials.json'
        default.parent.mkdir(parents=True)
        default.write_text('default-must-remain-unchanged')
        store = self.store()
        store._write_active_credentials_file('isolated-test-data')
        self.assertEqual((self.pool / '.credentials.json').read_text(), 'isolated-test-data')
        self.assertEqual(default.read_text(), 'default-must-remain-unchanged')

    def test_credentials_inherited_from_desktop_are_not_used(self):
        os.environ['CLAUDE_CODE_OAUTH_TOKEN'] = 'fake-host-token'
        os.environ['CLAUDE_SECURESTORAGE_CONFIG_DIR'] = '/wrong/store'
        configure_pool()
        self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', os.environ)
        self.assertNotIn('CLAUDE_SECURESTORAGE_CONFIG_DIR', os.environ)


    @unittest.skipUnless(sys.platform == 'win32', 'Windows paths')
    def test_windows_uses_the_laptop_config_folder_and_leaves_keychain_names(self):
        self.assertEqual(self.pool, self.home / '.claude')
        self.assertNotIn('CLAUDE_CONFIG_DIR', os.environ)  # setting it would move .claude.json
        self.assertEqual(self.credentials.CLAUDE_CODE_KEYCHAIN_SERVICE, 'Claude Code-credentials')
        self.assertEqual(self.credentials.CLAUDE_CODE_MANAGED_KEYCHAIN_SERVICE, 'Claude Code')
        self.assertEqual(self.switcher.CLAUDE_CODE_KEYCHAIN_SERVICE, 'Claude Code-credentials')

    @unittest.skipUnless(sys.platform == 'win32', 'Windows paths')
    def test_windows_keeps_a_configured_config_folder(self):
        os.environ['CLAUDE_CONFIG_DIR'] = str(self.home / 'custom')
        self.assertEqual(Path(configure_pool()), self.home / 'custom')
        self.assertEqual(os.environ['CLAUDE_CONFIG_DIR'], str(self.home / 'custom'))

    @unittest.skipUnless(sys.platform == 'win32', 'Windows paths')
    def test_windows_keeps_the_version_check_and_trust_patch(self):
        from claude_swap import oauth, usage_store
        import pool_launcher
        self.assertEqual(usage_store.RATE_LIMIT_TRUST_MAX_AGE_S, pool_launcher.BLOCKED_READING_TRUST_S)
        self.assertTrue(getattr(oauth.try_fetch_usage_for_account, 'live_usage_wrapper', False))
        with patch('importlib.metadata.version', return_value='1.2.0'):
            with self.assertRaises(RuntimeError):
                configure_pool()


if __name__ == '__main__':
    unittest.main()
