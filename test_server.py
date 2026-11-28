import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


def load_server():
    spec = importlib.util.spec_from_file_location('dashboard_server', Path(__file__).with_name('server.py'))
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    return server


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.home = Path(self.directory.name)
        self.home_patch = patch('pathlib.Path.home', return_value=self.home)
        self.home_patch.start()
        # Windows keeps data in %LOCALAPPDATA%; point that at the temporary folder as well.
        self.env_patch = patch.dict(os.environ, {'LOCALAPPDATA': str(self.home / 'AppData' / 'Local')})
        self.env_patch.start()
        for key in ('CLAUDE_POOL_DATA_DIR', 'CLAUDE_POOL_ROTATION_LOG', 'CLAUDE_CONFIG_DIR', 'CLAUDE_POOL_BRIDGE_URL'):
            os.environ.pop(key, None)
        self.server = load_server()

    def tearDown(self):
        self.env_patch.stop()
        self.home_patch.stop()
        self.directory.cleanup()

    def serve(self):
        from http.server import ThreadingHTTPServer
        import threading
        http=ThreadingHTTPServer(('127.0.0.1',0),self.server.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        return http.server_port

    def call(self,port,path,body=None,token=None,origin='http://127.0.0.1:8080'):
        import urllib.request
        import urllib.error
        headers={'Host':'127.0.0.1:8080','Content-Type':'application/json','Origin':origin}
        if token is not None:headers['X-Dashboard-Token']=token
        request=urllib.request.Request(f'http://127.0.0.1:{port}{path}',data=None if body is None else json.dumps(body).encode(),headers=headers)
        try:
            with urllib.request.urlopen(request) as response:return response.status,json.load(response)
        except urllib.error.HTTPError as error:
            try:return error.code,json.load(error)
            except ValueError:return error.code,None


class RecordedHistoryTests(ServerTestCase):
    def accounts(self, status='ok'):
        stamp = self.server.dt.datetime.now(self.server.dt.timezone.utc).isoformat()
        return [{'number': 1, 'email': 'test@example.com', 'alias': 'Work', 'usageStatus': status,
                 'usageFetchedAt': stamp, 'usage': {'fiveHour': {'pct': 4.0}, 'sevenDay': {'pct': 93.0}}}]

    def test_cached_source_reading_does_not_create_fake_history(self):
        accounts = self.accounts()
        self.server.record(accounts)
        self.server.record(accounts)
        with self.server.db() as con:
            rows = con.execute('SELECT label,session,weekly,observed FROM samples').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], ('Work', 4, 93, accounts[0]['usageFetchedAt']))

    def test_samples_keep_the_earlier_account_identity(self):
        self.server.record(self.accounts())
        expected = self.server.hashlib.sha256(b'claude-swap:1:test@example.com').hexdigest()[:20]
        with self.server.db() as con:
            self.assertEqual(con.execute('SELECT account FROM samples').fetchone()[0], expected)

    def test_failed_account_reading_is_not_recorded_as_fresh(self):
        self.server.record(self.accounts(status='relogin_required'))
        with self.server.db() as con:
            self.assertEqual(con.execute('SELECT count(*) FROM samples').fetchone()[0], 0)

    def test_switch_log_is_deduplicated_and_excludes_unexpected_fields(self):
        log = self.server.rotation_log()
        log.parent.mkdir(parents=True, exist_ok=True)
        event = {'event': 'switch', 'ts': '2026-11-02T10:00:00Z', 'from': {'number': 1},
                 'to': {'number': 2}, 'reason': 'limit', 'access_token': 'should-never-be-stored'}
        log.write_text('invalid JSON\n' + json.dumps(event) + '\n' + json.dumps(event) + '\n')
        self.server.record(None)
        self.server.record(None)
        with self.server.db() as con:
            rows = con.execute('SELECT payload FROM events').fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0][0])['to'], {'number': 2})
        self.assertNotIn('should-never-be-stored', rows[0][0])

    def test_account_actions_reject_invalid_slots_and_alias_injection(self):
        with patch.object(self.server, 'cli') as command:
            for payload in ({'action':'switch','slot':'1; bad'}, {'action':'rename','slot':1,'alias':'bad; command'}, {'action':'switch','slot':True}):
                with self.assertRaises(ValueError):
                    self.server.action(payload)
            command.assert_not_called()

    def test_removal_requires_explicit_confirmation(self):
        with patch.object(self.server, 'cli') as command:
            with self.assertRaises(ValueError):
                self.server.action({'action':'remove','slot':1})
            command.assert_not_called()

    def test_failed_mutation_resumes_rotation_and_unlocks_management(self):
        row={'number':1,'email':'test@example.com','active':True}
        with patch.object(self.server, 'read_accounts', return_value=[row]), \
             patch.object(self.server, 'pause_auto', return_value=True), \
             patch.object(self.server, 'resume_auto') as resume, \
             patch.object(self.server, 'cli', side_effect=ValueError('Credential is in use')):
            with self.assertRaises(ValueError):
                self.server.action({'action':'remove','slot':1,'confirmed':True})
            resume.assert_called_once_with(True)
            self.assertFalse(self.server.ACTION_LOCK.locked())

    def test_rename_uses_fixed_command_arguments(self):
        row={'number':1,'email':'test@example.com','active':True}
        with patch.object(self.server, 'read_accounts', return_value=[row]), \
             patch.object(self.server, 'pause_auto', return_value=False), \
             patch.object(self.server, 'resume_auto'), \
             patch.object(self.server, 'cli', return_value='') as command:
            self.server.action({'action':'rename','slot':1,'alias':'work'})
            self.assertEqual(command.call_args.args[0], [self.server.CSWAP,'alias','1','work'])

    def test_wrong_account_reauthentication_does_not_overwrite_saved_login(self):
        row={'number':1,'email':'expected@example.com','organizationUuid':'expected-org'}
        process=unittest.mock.Mock()
        process.stdout=[]
        process.wait.return_value=0
        self.server.ACTION_LOCK.acquire()
        with patch.object(self.server, 'read_accounts', return_value=[row]), \
             patch.object(self.server, 'pause_auto', return_value=True), \
             patch.object(self.server, 'resume_auto') as resume, \
             patch.object(self.server.subprocess, 'Popen', return_value=process), \
             patch.object(self.server, 'cli', return_value=json.dumps({'loggedIn':True,'authMethod':'claude.ai','email':'wrong@example.com','orgId':'wrong'})) as command:
            self.server.login_worker(1,'')
            self.assertEqual(command.call_count,1)
            self.assertEqual(self.server.LOGIN['status'],'error')
            self.assertIn('different account',self.server.LOGIN['message'])
            resume.assert_called_once_with(True)

    def run_connect(self, auth_email, expected_email, existing, saved=None):
        process = unittest.mock.Mock()
        process.stdout = []
        process.wait.return_value = 0
        self.server.ACTION_LOCK.acquire()
        reads = [existing, existing, saved or existing]
        with patch.object(self.server, 'read_accounts', side_effect=reads), \
             patch.object(self.server, 'pause_auto', return_value=False), \
             patch.object(self.server, 'resume_auto'), \
             patch.object(self.server.subprocess, 'Popen', return_value=process) as login, \
             patch.object(self.server, 'cli', return_value=json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'email': auth_email, 'orgId': 'new-org'})) as command:
            self.server.login_worker(None, '', None, expected_email)
            return command.call_args_list, login

    def test_connect_wrong_browser_account_never_saves_or_renames(self):
        calls, _ = self.run_connect('old@example.com', 'new@example.com', [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.server.LOGIN['status'], 'error')
        self.assertIn('No saved account was changed', self.server.LOGIN['message'])

    def test_connect_existing_email_never_starts_login(self):
        calls, login = self.run_connect('old@example.com', 'old@example.com', [{'number': 1, 'email': 'old@example.com'}])
        login.assert_not_called()
        self.assertEqual(calls, [])
        self.assertIn('already connected', self.server.LOGIN['message'])

    def test_connect_new_account_appends_and_preserves_existing_slot(self):
        old = {'number': 1, 'email': 'old@example.com', 'organizationUuid': 'old-org'}
        new = {'number': 2, 'email': 'new@example.com', 'organizationUuid': 'new-org'}
        calls, _ = self.run_connect(new['email'], new['email'], [old], [old, new])
        self.assertEqual(self.server.LOGIN['status'], 'complete')
        self.assertEqual(calls[1].args[0], [self.server.CSWAP, 'add', '--slot', '2'])
        self.assertEqual(calls[1].kwargs['input_text'], 'n\n')

    def test_cross_origin_action_request_is_rejected(self):
        from http.server import ThreadingHTTPServer
        import threading
        import urllib.request
        import urllib.error
        http=ThreadingHTTPServer(('127.0.0.1',0),self.server.Handler)
        thread=threading.Thread(target=http.serve_forever,daemon=True)
        thread.start()
        try:
            request=urllib.request.Request(f'http://127.0.0.1:{http.server_port}/api/accounts/action',
                    data=b'{"action":"switch","slot":1}',headers={'Host':'127.0.0.1:8080','Origin':'https://untrusted.example','Content-Type':'application/json','X-Dashboard-Token':self.server.CSRF})
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request)
            self.assertEqual(error.exception.code,403)
        finally:
            http.shutdown()
            http.server_close()

    def test_max_is_ranked_above_ultra_without_touching_default_login(self):
        with patch.object(self.server, 'cli', return_value='') as command:
            self.server.assign_role({'number':2,'email':'max@example.com','organizationUuid':'max-org'}, 'max')
            self.assertEqual(command.call_args.args[0], [self.server.CSWAP,'priority','2','100'])
            self.server.assign_role({'number':3,'email':'ultra@example.com','organizationUuid':'ultra-org'}, 'ultra')
            self.assertEqual(command.call_args.args[0], [self.server.CSWAP,'priority','3','0'])
            roles=json.loads(self.server.ROLE_FILE.read_text())
            self.assertEqual(roles['max@example.com|max-org'],'max')
            self.assertEqual(roles['ultra@example.com|ultra-org'],'ultra')


    @unittest.skipIf(sys.platform == 'win32', 'Chats reads macOS processes; Windows hides it (see WindowsServerTests)')
    def test_chats_view_is_proxied_through_the_bridge(self):
        port=self.serve()
        with patch.object(self.server,'REMOTE_BRIDGE',True),patch('bridge_client.request',return_value={'chats':[],'totals':{'chats':0}}) as request:
            status,value=self.call(port,'/api/chats')
        self.assertEqual(status,200);self.assertEqual(value['totals'],{'chats':0})
        self.assertEqual(request.call_args.args[0],'chats')
        with patch.object(self.server,'REMOTE_BRIDGE',True),patch('bridge_client.request',side_effect=ValueError('The macOS credential bridge is unavailable')):
            status,value=self.call(port,'/api/chats')
        self.assertEqual(status,502);self.assertIn('unavailable',value['error'])

    @unittest.skipIf(sys.platform == 'win32', 'Chats reads macOS processes; Windows hides it (see WindowsServerTests)')
    def test_chat_stop_needs_the_dashboard_token_and_forwards_only_the_session_id(self):
        port=self.serve()
        body={'sessionId':'local_aaaaaaaa-0000-4000-8000-000000000001','pid':1}
        with patch.object(self.server,'REMOTE_BRIDGE',True),patch('bridge_client.request',return_value={'stopped':{'pid':61}}) as request:
            self.assertEqual(self.call(port,'/api/chats/stop',body)[0],403)
            self.assertEqual(self.call(port,'/api/chats/stop',body,token=self.server.CSRF,origin='https://untrusted.example')[0],403)
            request.assert_not_called()
            status,value=self.call(port,'/api/chats/stop',body,token=self.server.CSRF)
        self.assertEqual(status,200);self.assertEqual(value['stopped']['pid'],61)
        self.assertEqual(request.call_args.args[:2],('chats/stop',{'sessionId':body['sessionId']}))
        with patch.object(self.server,'REMOTE_BRIDGE',True),patch('bridge_client.request',side_effect=ValueError('Chat "x" has no running process; nothing was stopped.')):
            status,value=self.call(port,'/api/chats/stop',body,token=self.server.CSRF)
        self.assertEqual(status,400);self.assertIn('nothing was stopped',value['error'])


    @unittest.skipIf(sys.platform == 'win32', 'Chats reads macOS processes; Windows hides it (see WindowsServerTests)')
    def test_without_the_bridge_the_server_uses_the_local_chats_module(self):
        import chats
        port=self.serve()
        with patch.object(self.server,'REMOTE_BRIDGE',False),patch.object(chats,'snapshot',return_value={'chats':[],'cap':10}) as snapshot,\
                patch.object(chats,'stop',return_value={'stopped':{'pid':61}}) as stop,patch('bridge_client.request') as request:
            self.assertEqual(self.call(port,'/api/chats'),(200,{'chats':[],'cap':10}))
            status,_=self.call(port,'/api/chats/stop',{'sessionId':'local_x','pid':5},token=self.server.CSRF)
        self.assertEqual(status,200);snapshot.assert_called_once()
        stop.assert_called_once_with({'sessionId':'local_x'});request.assert_not_called()


@unittest.skipUnless(sys.platform == 'win32', 'Windows paths')
class WindowsServerTests(ServerTestCase):
    """Windows runs natively: launcher with Claude Swap's Python, rotation thread, no Chats, no CodexBar."""
    def test_data_folder_is_localappdata(self):
        self.assertEqual(self.server.DATA, self.home / 'AppData' / 'Local' / 'claude-usage-dashboard')
        self.assertEqual(self.server.rotation_log(), self.server.DATA / 'rotation.jsonl')
        self.server.private(self.server.DATA / 'missing-file')  # chmod failures never escape on Windows

    def test_cswap_always_runs_the_launcher_with_claude_swaps_python(self):
        cswap = Path(self.server.CSWAP)
        self.assertEqual(cswap.name, 'python.exe')
        self.assertEqual(cswap.parent.parent.name, 'claude-swap')
        self.assertEqual(self.server.windows_command([self.server.CSWAP, 'list', '--json']),
                         [self.server.CSWAP, self.server.LAUNCHER, 'list', '--json'])
        self.assertEqual(Path(self.server.LAUNCHER).name, 'pool_launcher.py')
        self.assertEqual(self.server.windows_command([self.server.CLAUDE, 'auth', 'status']), [self.server.CLAUDE, 'auth', 'status'])

    def test_cli_uses_fixed_arguments_and_a_clean_environment(self):
        import subprocess
        done = subprocess.CompletedProcess([], 0, '{}', '')
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': 'x', 'CLAUDE_CODE_OAUTH_TOKEN': 'x', 'CLAUDE_SECURESTORAGE_CONFIG_DIR': 'x'}), \
             patch.object(self.server.subprocess, 'run', return_value=done) as run:
            self.server.cli([self.server.CSWAP, 'priority'])
        args, kwargs = run.call_args.args[0], run.call_args.kwargs
        self.assertEqual(args, [self.server.CSWAP, self.server.LAUNCHER, 'priority'])
        self.assertEqual(kwargs['creationflags'], subprocess.CREATE_NO_WINDOW)
        self.assertNotIn('shell', kwargs)
        env = kwargs['env']
        for key in ('ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_SECURESTORAGE_CONFIG_DIR', 'CLAUDE_CONFIG_DIR'):
            self.assertNotIn(key, env)
        self.assertEqual(self.server.POOL, self.home / '.claude')

    def test_a_configured_config_folder_is_kept(self):
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.home / 'custom')}):
            server = load_server()
            self.assertEqual(server.POOL, self.home / 'custom')
            self.assertEqual(server.windows_env()['CLAUDE_CONFIG_DIR'], str(self.home / 'custom'))

    def test_errors_are_redacted(self):
        import subprocess
        failed = subprocess.CompletedProcess([], 1, '', 'bad Bearer abc123 and sk-ant-secret')
        with patch.object(self.server.subprocess, 'run', return_value=failed):
            with self.assertRaises(ValueError) as error:
                self.server.cli([self.server.CSWAP, 'list'])
        self.assertNotIn('abc123', str(error.exception))
        self.assertNotIn('sk-ant-secret', str(error.exception))

    def test_sign_in_pauses_the_rotation_thread_with_the_marker(self):
        self.assertTrue(self.server.pause_auto())
        self.assertTrue(self.server.PAUSED_ROTATION.exists())
        with patch.object(self.server, 'cli') as command:
            self.assertEqual(self.server.rotate(), {'skipped': 'sign-in-paused', 'events': []})
            command.assert_not_called()
        self.server.resume_auto(True)
        self.assertFalse(self.server.PAUSED_ROTATION.exists())

    def test_rotation_waits_for_account_actions(self):
        self.server.ACTION_LOCK.acquire()
        try:
            with patch.object(self.server, 'cli') as command:
                self.assertEqual(self.server.rotate()['skipped'], 'account-action-in-progress')
                command.assert_not_called()
        finally:
            self.server.ACTION_LOCK.release()

    def test_rotation_thread_logs_decisions_without_extra_fields(self):
        output = json.dumps({'event': 'no-switch', 'ts': '2026-11-28T16:00:00Z', 'reason': 'below-threshold', 'access_token': 'never-stored'}) + '\nnot json\n'
        self.server.ROTATION_STOP.wait = lambda timeout: self.server.ROTATION_STOP.set()  # one pass only
        with patch.object(self.server, 'cli', return_value=output) as command, \
             patch.object(self.server, 'read_accounts', return_value=[]):
            self.server.rotation_worker()
        self.assertEqual(command.call_args.args[0], [self.server.CSWAP, 'auto', '--once', '--json'])
        self.assertEqual(command.call_args.kwargs['allowed_return_codes'], (0, 2, 3))
        lines = self.server.rotation_log().read_text().splitlines()
        self.assertEqual([json.loads(line)['event'] for line in lines], ['no-switch'])
        self.assertNotIn('never-stored', lines[0])
        beat = json.loads((self.server.DATA / 'rotation-heartbeat.json').read_text())
        self.assertEqual(beat['state'], 'ok')
        self.assertFalse(self.server.ACTION_LOCK.locked())

    def test_rotation_without_a_decision_is_retried_not_logged(self):
        self.server.ROTATION_STOP.wait = lambda timeout: self.server.ROTATION_STOP.set()
        with patch.object(self.server, 'cli', return_value='{"event":"debug"}\n'):
            self.server.rotation_worker()
        self.assertFalse(self.server.rotation_log().exists())
        self.assertEqual(json.loads((self.server.DATA / 'rotation-heartbeat.json').read_text())['state'], 'retrying')

    def test_refresh_does_not_call_codexbar(self):
        with patch.object(self.server, 'read_accounts', return_value=[]), \
             patch.object(self.server, 'fetch_cost', side_effect=AssertionError('CodexBar is macOS-only')) as cost, \
             patch.object(self.server, 'fetch_activity', return_value={'buckets': []}):
            self.server.refresh()
        cost.assert_not_called()
        self.assertEqual(self.server.STATE['errors'], {})
        self.assertIsNone(self.server.STATE['cost'])

    def test_chats_routes_are_hidden_and_platform_is_reported(self):
        port = self.serve()
        self.assertEqual(self.call(port, '/api/chats')[0], 404)
        self.assertEqual(self.call(port, '/api/chats/stop', {'sessionId': 'local_x'}, token=self.server.CSRF)[0], 404)
        status, value = self.call(port, '/api/data')
        self.assertEqual(status, 200)
        self.assertEqual(value['platform'], 'win32')

    def test_login_link_from_the_windows_cli_is_recognised(self):
        self.assertTrue('https://claude.com/cai/oauth/authorize?code=true'.startswith(self.server.LOGIN_URL_PREFIXES))
        self.assertFalse('https://example.com/oauth/authorize?x'.startswith(self.server.LOGIN_URL_PREFIXES))

    def test_a_second_server_cannot_share_the_port(self):
        first = self.server.LocalServer(('127.0.0.1', 0), self.server.Handler)
        self.addCleanup(first.server_close)
        with self.assertRaises(OSError):
            self.server.LocalServer(('127.0.0.1', first.server_port), self.server.Handler)

    def test_a_restart_binds_while_old_connections_are_in_time_wait(self):
        import threading
        first = self.server.LocalServer(('127.0.0.1', 0), self.server.Handler)
        port = first.server_port
        threading.Thread(target=first.serve_forever, daemon=True).start()
        for _ in range(3):
            self.assertEqual(self.call(port, '/health')[0], 200)  # the server closes these first: TIME_WAIT
        first.shutdown()
        first.server_close()
        second = self.server.LocalServer(('127.0.0.1', port), self.server.Handler)
        second.server_close()


if __name__ == '__main__':
    unittest.main()
