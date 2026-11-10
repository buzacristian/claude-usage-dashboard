import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class RecordedHistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.home = Path(self.directory.name)
        self.home_patch = patch('pathlib.Path.home', return_value=self.home)
        self.home_patch.start()
        spec = importlib.util.spec_from_file_location('dashboard_server', Path(__file__).with_name('server.py'))
        self.server = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.server)

    def tearDown(self):
        self.home_patch.stop()
        self.directory.cleanup()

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
        log = self.home / 'Library/Logs/com.fluks.claude-swap-auto.log'
        log.parent.mkdir(parents=True)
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

    def test_chats_view_is_proxied_through_the_bridge(self):
        port=self.serve()
        with patch.object(self.server,'REMOTE_BRIDGE',True),patch('bridge_client.request',return_value={'chats':[],'totals':{'chats':0}}) as request:
            status,value=self.call(port,'/api/chats')
        self.assertEqual(status,200);self.assertEqual(value['totals'],{'chats':0})
        self.assertEqual(request.call_args.args[0],'chats')
        with patch.object(self.server,'REMOTE_BRIDGE',True),patch('bridge_client.request',side_effect=ValueError('The macOS credential bridge is unavailable')):
            status,value=self.call(port,'/api/chats')
        self.assertEqual(status,502);self.assertIn('unavailable',value['error'])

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


    def test_without_the_bridge_the_server_uses_the_local_chats_module(self):
        import chats
        port=self.serve()
        with patch.object(self.server,'REMOTE_BRIDGE',False),patch.object(chats,'snapshot',return_value={'chats':[],'cap':10}) as snapshot,\
                patch.object(chats,'stop',return_value={'stopped':{'pid':61}}) as stop,patch('bridge_client.request') as request:
            self.assertEqual(self.call(port,'/api/chats'),(200,{'chats':[],'cap':10}))
            status,_=self.call(port,'/api/chats/stop',{'sessionId':'local_x','pid':5},token=self.server.CSRF)
        self.assertEqual(status,200);snapshot.assert_called_once()
        stop.assert_called_once_with({'sessionId':'local_x'});request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
