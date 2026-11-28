import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from claude_swap import oauth, usage_store

import live_usage

TOKEN = 'fake-access-token-not-real'
NOW = time.time()
EVENT = {'type': 'rate_limit_event', 'rate_limit_info': {
    'status': 'allowed', 'resetsAt': NOW + 3600, 'rateLimitType': 'five_hour', 'unifiedWindows': {
        'five_hour': {'utilization': 0.33, 'resetsAt': NOW + 3600, 'status': 'allowed'},
        'seven_day': {'utilization': 0.69, 'resetsAt': NOW + 86400, 'status': 'allowed'}}}}


def stream(*events):
    return '\n'.join(json.dumps(e) for e in events) + '\n'


def creds(expires_at=None, token=TOKEN):
    expires_at = (NOW + 3600) * 1000 if expires_at is None else expires_at
    return json.dumps({'claudeAiOauth': {'accessToken': token, 'refreshToken': 'fake-refresh', 'expiresAt': expires_at}})


class LiveUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.run = Mock(return_value=subprocess.CompletedProcess([], 0, stream({'type': 'system'}, EVENT), ''))
        self.original = Mock(return_value=oauth.UsageOutcome({'five_hour': {'pct': 1.0}}))
        self.contexts = [patch('pathlib.Path.home', return_value=self.home), patch.object(subprocess, 'run', self.run),
                         patch.object(oauth, 'try_fetch_usage_for_account', self.original)]
        for context in self.contexts:
            context.start()
        live_usage.install()
        self.fetch = oauth.try_fetch_usage_for_account

    def tearDown(self):
        for context in reversed(self.contexts):
            context.stop()
        self.temp.cleanup()

    def blocked(self, retry_after=None):
        return oauth.UsageOutcome(None, error='http-429', retry_after_s=retry_after)

    # Event parsing

    def test_reads_both_windows_as_percentages(self):
        usage = live_usage.read_live_usage(TOKEN)
        self.assertAlmostEqual(usage['five_hour']['pct'], 33.0)
        self.assertAlmostEqual(usage['seven_day']['pct'], 69.0)
        self.assertEqual(usage['seven_day']['resets_at'], live_usage._window(0, NOW + 86400)['resets_at'])
        self.assertIn('countdown', usage['five_hour'])

    def test_uses_the_last_event(self):
        later = json.loads(json.dumps(EVENT))
        later['rate_limit_info']['unifiedWindows']['five_hour']['utilization'] = 0.5
        self.run.return_value.stdout = stream(EVENT, later)
        self.assertAlmostEqual(live_usage.read_live_usage(TOKEN)['five_hour']['pct'], 50.0)

    def test_account_without_five_hour_window(self):
        event = {'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': {
            'seven_day': {'utilization': 0.1, 'resetsAt': NOW + 86400}}}}
        self.run.return_value.stdout = stream(event)
        usage = live_usage.read_live_usage(TOKEN)
        self.assertNotIn('five_hour', usage)
        self.assertAlmostEqual(usage['seven_day']['pct'], 10.0)

    def test_legacy_event_shape(self):
        event = {'type': 'rate_limit_event', 'rate_limit_info': {
            'status': 'allowed', 'rateLimitType': 'seven_day', 'utilization': 0.42, 'resetsAt': NOW + 86400}}
        self.run.return_value.stdout = stream(event)
        usage = live_usage.read_live_usage(TOKEN)
        self.assertEqual(list(usage), ['seven_day'])
        self.assertAlmostEqual(usage['seven_day']['pct'], 42.0)

    def test_junk_or_missing_event_gives_none(self):
        for stdout in ('', 'not json\n{"type":"result"}\n[1,2]\n', stream({'type': 'rate_limit_event', 'rate_limit_info': {}}),
                       stream({'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': {'five_hour': {'utilization': 'x'}}}})):
            self.run.return_value.stdout = stdout
            self.assertIsNone(live_usage.read_live_usage(TOKEN), stdout)

    def test_timeout_gives_none(self):
        self.run.side_effect = subprocess.TimeoutExpired('claude', 20)
        self.assertIsNone(live_usage.read_live_usage(TOKEN))

    def test_missing_binary_gives_none(self):
        self.run.side_effect = FileNotFoundError()
        self.assertIsNone(live_usage.read_live_usage(TOKEN))

    def test_non_zero_exit_carrying_an_event_still_reads(self):
        self.run.return_value = subprocess.CompletedProcess([], 1, stream(EVENT, {'type': 'result', 'is_error': True}), 'boom')
        self.assertAlmostEqual(live_usage.read_live_usage(TOKEN)['seven_day']['pct'], 69.0)

    def test_child_runs_isolated_with_token_only_in_env(self):
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x', 'ANTHROPIC_AUTH_TOKEN': 'x', 'ANTHROPIC_BASE_URL': 'x',
                                     'CLAUDE_SECURESTORAGE_CONFIG_DIR': 'x', 'CLAUDE_CODE_PLUGIN_DIRS': 'x',
                                     'CLAUDE_CODE_PLUGIN_DIR_WATCH': 'x', 'CLAUDE_CONFIG_DIR': '/pool', 'KEEP_ME': '1'}):
            live_usage.read_live_usage(TOKEN)
        argv, kwargs = self.run.call_args.args[0], self.run.call_args.kwargs
        expected = live_usage.claude_binary() if sys.platform == 'win32' else str(self.home / '.local/bin/claude')
        self.assertEqual(argv[0], expected)
        self.assertFalse(any(TOKEN in arg for arg in argv))
        env = kwargs['env']
        self.assertEqual(env['CLAUDE_CODE_OAUTH_TOKEN'], TOKEN)
        self.assertEqual(env['KEEP_ME'], '1')
        for key in live_usage._DROPPED_ENV:
            self.assertNotIn(key, env)
        self.assertEqual(env['CLAUDE_CONFIG_DIR'], kwargs['cwd'])
        self.assertNotEqual(kwargs['cwd'], '/pool')
        self.assertFalse(Path(kwargs['cwd']).exists(), 'temporary config dir must be removed')
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['timeout'], 20)

    # Wrapper

    def test_429_gives_a_live_reading_and_records_the_deadline(self):
        self.original.return_value = self.blocked(retry_after=3600)
        with self.assertLogs('claude-swap', 'INFO') as logs:
            outcome = self.fetch('3', 'person@example.com', creds(), False)
        self.assertIsNone(outcome.error)
        self.assertAlmostEqual(outcome.usage['five_hour']['pct'], 33.0)
        deadline = live_usage.read_blocks()['3']
        expected = time.time() + 3600 + usage_store.RETRY_AFTER_MARGIN_S
        self.assertAlmostEqual(deadline, expected, delta=5)
        line = ' '.join(logs.output)
        self.assertIn('account 3', line)
        self.assertIn('33%', line)
        self.assertNotIn('person@example.com', line)
        self.assertNotIn(TOKEN, line)
        path = live_usage.blocks_path()
        if sys.platform != 'win32':  # Windows has no POSIX permission bits
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(TOKEN, path.read_text())

    def test_inside_a_block_the_endpoint_is_not_called(self):
        self.original.return_value = self.blocked()
        self.fetch('3', 'e', creds(), False)
        self.original.reset_mock()
        outcome = self.fetch('3', 'e', creds(), is_active=True)
        self.original.assert_not_called()
        self.assertAlmostEqual(outcome.usage['seven_day']['pct'], 69.0)
        # Other accounts are not affected by account 3's block.
        self.fetch('4', 'e', creds(), False)
        self.original.assert_called_once()

    def test_after_the_deadline_the_endpoint_is_called_and_success_clears(self):
        self.original.return_value = self.blocked()
        self.fetch('3', 'e', creds(), False)
        later = time.time() + usage_store.RETRY_AFTER_MARGIN_S + 1
        self.original.reset_mock(return_value=True)
        self.original.return_value = oauth.UsageOutcome({'five_hour': {'pct': 9.0}})
        self.run.reset_mock()
        with patch('live_usage.time.time', return_value=later):
            outcome = self.fetch('3', 'e', creds(), False)
        self.original.assert_called_once()
        self.run.assert_not_called()
        self.assertEqual(outcome.usage, {'five_hour': {'pct': 9.0}})
        self.assertEqual(live_usage.read_blocks(), {})

    def test_failed_probe_keeps_the_429_outcome(self):
        blocked = self.blocked(retry_after=60)
        self.original.return_value = blocked
        self.run.return_value.stdout = 'junk'
        self.assertIs(self.fetch('3', 'e', creds(), False), blocked)
        self.assertIn('3', live_usage.read_blocks())

    def test_failed_probe_inside_a_block_reports_a_429(self):
        self.original.return_value = self.blocked()
        self.fetch('3', 'e', creds(), False)
        self.original.reset_mock()
        self.run.side_effect = subprocess.TimeoutExpired('claude', 20)
        outcome = self.fetch('3', 'e', creds(), False)
        self.original.assert_not_called()
        self.assertEqual((outcome.usage, outcome.error, outcome.retry_after_s), (None, 'http-429', None))

    def test_expired_token_never_skips_or_probes(self):
        self.original.return_value = self.blocked()
        self.fetch('3', 'e', creds(), False)
        self.original.reset_mock()
        self.run.reset_mock()
        expired = creds(expires_at=(NOW - 60) * 1000)
        refused = self.blocked()
        self.original.return_value = refused
        self.assertIs(self.fetch('3', 'e', expired, False, persist_credentials=None), refused)
        self.original.assert_called_once_with('3', 'e', expired, False, persist_credentials=None)
        self.run.assert_not_called()

    def test_non_429_errors_pass_through_and_clear(self):
        self.original.return_value = self.blocked()
        self.fetch('3', 'e', creds(), False)
        later = time.time() + usage_store.RETRY_AFTER_MARGIN_S + 1
        for error in ('http-401', 'timeout', 'no-access-token', 'refresh-failed'):
            failure = oauth.UsageOutcome(None, error=error)
            self.original.return_value = failure
            self.run.reset_mock()
            with patch('live_usage.time.time', return_value=later):
                self.assertIs(self.fetch('3', 'e', creds(), False), failure)
            self.run.assert_not_called()
        self.assertEqual(live_usage.read_blocks(), {})

    def test_corrupt_block_file_counts_as_empty(self):
        path = live_usage.blocks_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        for text in ('{not json', '[1]', '{"3": "soon", "4": true}'):
            path.write_text(text)
            self.assertEqual(live_usage.read_blocks(), {})
            self.original.reset_mock()
            self.fetch('3', 'e', creds(), False)
            self.original.assert_called_once()

    def test_wrapping_is_idempotent(self):
        live_usage.install()
        live_usage.install()
        self.assertIs(oauth.try_fetch_usage_for_account, self.fetch)
        self.assertIs(self.fetch.original, self.original)
        # fetch_usage_for_account resolves the module global, so it goes through the wrapper too.
        self.assertEqual(oauth.fetch_usage_for_account('3', 'e', creds(), False), {'five_hour': {'pct': 1.0}})
        self.original.assert_called_once()

    def test_configure_pool_installs_the_wrapper_once(self):
        from pool_launcher import configure_pool
        with patch.dict(os.environ), patch.object(usage_store, 'RATE_LIMIT_TRUST_MAX_AGE_S', usage_store.RATE_LIMIT_TRUST_MAX_AGE_S), \
                patch.object(usage_store.UsageEntry, 'fresh', usage_store.UsageEntry.fresh), self.keychain_constants(), \
                patch.object(oauth, 'try_fetch_usage_for_account', self.original):
            configure_pool()
            wrapper = oauth.try_fetch_usage_for_account
            configure_pool()
            self.assertIs(oauth.try_fetch_usage_for_account, wrapper)
            self.assertIs(wrapper.live_usage_wrapper, True)
            self.assertIs(wrapper.original, self.original)

    def keychain_constants(self):
        from contextlib import ExitStack
        from claude_swap import credentials, switcher
        stack = ExitStack()
        for module, name in ((credentials, 'CLAUDE_CODE_KEYCHAIN_SERVICE'), (credentials, 'CLAUDE_CODE_MANAGED_KEYCHAIN_SERVICE'),
                             (switcher, 'CLAUDE_CODE_KEYCHAIN_SERVICE')):
            stack.enter_context(patch.object(module, name, getattr(module, name)))
        return stack


@unittest.skipUnless(sys.platform == 'win32', 'Windows paths')
class WindowsLiveUsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.contexts = [patch('pathlib.Path.home', return_value=self.home), patch.dict(os.environ)]
        for context in self.contexts:
            context.start()
        os.environ.pop('CLAUDE_CONFIG_DIR', None)

    def tearDown(self):
        for context in reversed(self.contexts):
            context.stop()
        self.temp.cleanup()

    def test_claude_is_found_on_path(self):
        with patch('shutil.which', return_value='claude-found-on-path.exe') as which:
            self.assertEqual(live_usage.claude_binary(), 'claude-found-on-path.exe')
        which.assert_called_once_with('claude')
        with patch('shutil.which', return_value=None):
            self.assertEqual(live_usage.claude_binary(), str(self.home / '.local/bin/claude.exe'))

    def test_blocks_live_in_the_laptop_config_folder(self):
        self.assertEqual(live_usage.blocks_path(), self.home / '.claude' / 'usage-blocks.json')
        os.environ['CLAUDE_CONFIG_DIR'] = str(self.home / 'custom')
        self.assertEqual(live_usage.blocks_path(), self.home / 'custom' / 'usage-blocks.json')

    def test_probe_runs_without_a_console_window(self):
        run = Mock(return_value=subprocess.CompletedProcess([], 0, stream(EVENT), ''))
        with patch.object(subprocess, 'run', run):
            self.assertAlmostEqual(live_usage.read_live_usage(TOKEN)['five_hour']['pct'], 33.0)
        self.assertEqual(run.call_args.kwargs['creationflags'], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(run.call_args.kwargs['encoding'], 'utf-8')


if __name__ == '__main__':
    unittest.main()
