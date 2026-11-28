import http.client
import importlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import unittest.mock
import http.client as http_client_module
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import sys

if sys.platform == 'win32':
    raise unittest.SkipTest('The native bridge and Chats are macOS-only (Keychain, launchctl, ps); not used on Windows.')

class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.token = Path(self.temp.name)/'token'
        self.token.write_text('test-only-bridge-token-at-least-thirty-two-characters')
        with patch.dict(os.environ, {'CLAUDE_POOL_BRIDGE_TOKEN_FILE':str(self.token)}):
            self.bridge = importlib.import_module('native_bridge')
        self.saved_token = self.bridge.TOKEN
        self.bridge.TOKEN = self.token.read_text()
        self.http = ThreadingHTTPServer(('127.0.0.1',0), self.bridge.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def tearDown(self):
        self.http.shutdown();self.http.server_close()
        self.bridge.TOKEN = self.saved_token
        self.temp.cleanup()

    def request(self,path,body=None,authenticated=True):
        connection=http.client.HTTPConnection(*self.http.server_address,timeout=3)
        headers={'Content-Type':'application/json'}
        if authenticated:headers['Authorization']='Bearer '+self.token.read_text()
        connection.request('POST' if body is not None else 'GET',path,body=body,headers=headers)
        result=connection.getresponse(); status=result.status;payload=json.loads(result.read());connection.close()
        return status,payload

    def test_bridge_requires_authentication(self):
        status,_=self.request('/health',authenticated=False)
        self.assertEqual(status,403)

    def test_only_fixed_operations_are_exposed(self):
        with patch.object(self.bridge.server,'cli') as cli:
            status,_=self.request('/execute',json.dumps({'command':'whoami'}))
            self.assertEqual(status,404);cli.assert_not_called()

    def test_management_response_contains_metadata_not_credentials(self):
        status,value=self.request('/management')
        self.assertEqual(status,200)
        self.assertEqual(set(value),{'management','login','actionBusy'})

    def test_malformed_json_cannot_start_an_action(self):
        with patch.object(self.bridge.server,'action') as action:
            status,_=self.request('/action','not json')
            self.assertEqual(status,400);action.assert_not_called()

    def test_invalid_switch_slot_never_reaches_a_command(self):
        with patch.object(self.bridge.server,'cli') as cli:
            status,_=self.request('/action',json.dumps({'action':'switch','slot':'1; command'}))
            self.assertEqual(status,400);cli.assert_not_called()

    def test_rotation_skips_while_account_action_holds_lock(self):
        self.bridge.server.ACTION_LOCK.acquire()
        try:
            with patch.object(self.bridge.server,'cli') as cli:
                self.assertEqual(self.bridge.rotate()['skipped'],'account-action-in-progress')
                cli.assert_not_called()
        finally:self.bridge.server.ACTION_LOCK.release()

    def test_paused_login_prevents_rotation(self):
        marker=Path(self.temp.name)/'paused';marker.write_text('{}')
        with patch.object(self.bridge.server,'PAUSED_ROTATION',marker),patch.object(self.bridge.server,'cli') as cli:
            self.assertEqual(self.bridge.rotate()['skipped'],'sign-in-paused');cli.assert_not_called()

    def test_docker_pause_resume_does_not_launch_a_second_native_rotator(self):
        marker=Path(self.temp.name)/'paused'
        with patch.object(self.bridge.server,'PAUSED_ROTATION',marker),patch.object(self.bridge.server,'NATIVE_BRIDGE',True),patch.object(self.bridge.server.subprocess,'run') as command:
            self.assertTrue(self.bridge.server.pause_auto());self.assertTrue(marker.exists())
            self.bridge.server.resume_auto(True);self.assertFalse(marker.exists());command.assert_not_called()

    def test_no_switch_is_a_successful_rotation_check(self):
        output=json.dumps({'event':'poll'})+'\n'+json.dumps({'event':'no-switch','reason':'cooldown'})
        marker=Path(self.temp.name)/'not-paused'
        with patch.object(self.bridge.server,'PAUSED_ROTATION',marker),patch.object(self.bridge.server,'cli',return_value=output) as cli,patch.object(self.bridge.server,'read_accounts',return_value=[]):
            result=self.bridge.rotate()
            self.assertEqual(result['events'][-1]['event'],'no-switch')
            self.assertEqual(cli.call_args.kwargs['allowed_return_codes'],(0,2,3))

    def test_client_rejects_arbitrary_operations(self):
        from bridge_client import request
        with self.assertRaises(ValueError):request('shell',{'command':'whoami'})


LOCAL_A='local_aaaaaaaa-0000-4000-8000-000000000001'
LOCAL_B='local_bbbbbbbb-0000-4000-8000-000000000002'
CLI_A='11111111-1111-4111-8111-111111111111'
CLI_B='22222222-2222-4222-8222-222222222222'
LSTART='Tue Nov 10 07:31:30 2026'


class ChatsTests(unittest.TestCase):
    """Fixtures only: nothing here lists or signals a real process."""
    def setUp(self):
        import chats
        self.chats=chats
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        self.paths={'CHAT_CODE':root/'Claude/claude-code','SESSIONS':root/'Claude/claude-code-sessions',
                    'PID_RECORDS':root/'dot-claude/sessions','LOG_DIR':root/'Logs','RUNS':root/'runs'}
        for path in self.paths.values():path.mkdir(parents=True)
        self.patches=[patch.object(chats,k,v) for k,v in self.paths.items()]
        for item in self.patches:item.start()
        chats._LOG_CACHE.clear();chats._META_CACHE.clear()
        self.binary=str(self.paths['CHAT_CODE'])+'/2.1.309/5af865b9901c/claude.app/Contents/MacOS/claude'
        self.session(LOCAL_A,CLI_A,'Alpha chat');self.session(LOCAL_B,CLI_B,'Beta chat')

    def tearDown(self):
        for item in self.patches:item.stop()
        self.chats._LOG_CACHE.clear();self.chats._META_CACHE.clear()
        self.temp.cleanup()

    def session(self,local,cli,title,**extra):
        folder=self.paths['SESSIONS']/'acct'/'org';folder.mkdir(parents=True,exist_ok=True)
        (folder/(local+'.json')).write_text(json.dumps({'sessionId':local,'cliSessionId':cli,'title':title,'cwd':'/tmp/x',
            'model':'claude-opus-5-5','lastActivityAt':1794296493780,'createdAt':1794295890914,'isArchived':False,**extra}))

    def record(self,pid,cli,local,start=LSTART):
        (self.paths['PID_RECORDS']/f'{pid}.json').write_text(json.dumps({'pid':pid,'sessionId':cli,'hostSessionId':local,
            'procStart':start,'status':'idle'}))

    def ps(self,*rows):
        """rows: (pid, ppid, rss_kb, etime, command)"""
        return '\n'.join(f'{pid} {ppid} {rss} 1.5 {etime} {LSTART} {command}' for pid,ppid,rss,etime,command in rows)+'\n'

    def same(self,text):
        """A recheck that finds each fixture process unchanged."""
        rows={r['pid']:r for r in self.chats.parse_ps(text)}
        return lambda pid:(rows[pid]['lstart'],rows[pid]['command']) if pid in rows else (None,None)

    def chat_cmd(self,extra=''):
        return f'{self.binary} --output-format stream-json --verbose --input-format stream-json --model=claude-opus-5-5 {extra}'.strip()

    def log(self,text,name='main.log'):
        (self.paths['LOG_DIR']/name).write_text(text)

    def test_ps_lines_keep_only_desktop_chat_processes(self):
        text=self.ps((10,1,500,'06-12:14:41',f'/Applications/Claude.app/Contents/Helpers/disclaimer --pgroup -- {self.chat_cmd()}'),
                     (11,10,116464,'06-12:14:41',self.chat_cmd(f'--resume={CLI_A} --settings {{"a": [1, 2]}}')),
                     (12,1,9000,'10:00','/Users/me/.local/bin/claude --output-format stream-json -p'),
                     (13,1,9000,'01:00:24','/Applications/Claude.app/Contents/Frameworks/Claude Helper.app/Contents/MacOS/Claude Helper --type=utility'))
        rows=self.chats.parse_ps(text,now=1_000_000)
        self.assertEqual([r['pid'] for r in rows],[10,11,12,13])
        chat=[r for r in rows if self.chats.chat_binary(r['command'])]
        self.assertEqual([r['pid'] for r in chat],[11])
        self.assertEqual(chat[0]['uptime'],6*86400+12*3600+14*60+41)
        self.assertEqual(chat[0]['rssBytes'],116464*1024)
        self.assertEqual(chat[0]['lstart'],LSTART)
        self.assertEqual(self.chats.parse_etime('10:00'),600);self.assertEqual(self.chats.parse_etime('01:00:24'),3624)

    def test_new_chat_is_identified_by_its_own_pid_record_and_reused_pids_are_ignored(self):
        self.record(21,CLI_B,LOCAL_B)
        row=self.chats.parse_ps(self.ps((21,20,1000,'05:00',self.chat_cmd())))[0]
        self.assertEqual(self.chats.identify(row)['sessionId'],LOCAL_B)
        self.record(21,CLI_B,LOCAL_B,start='Mon Nov  9 01:00:00 2026')
        self.assertIsNone(self.chats.identify(row)['sessionId'])

    def test_cron_jobs_count_only_since_process_start_with_the_72_hour_rule(self):
        now=time.mktime(time.strptime('2026-11-10 12:00:00','%Y-%m-%d %H:%M:%S'))
        self.log('\n'.join([
            f'2026-11-10 08:00:00 [info] [CCD] Session {LOCAL_A} cron old1 confirmed (active: 1)',   # before the process started
            f'2026-11-10 10:00:00 [info] [CCD] Session {LOCAL_A} cron keep1 confirmed (active: 1)',
            f'2026-11-10 10:05:00 [info] [CCD] Session {LOCAL_A} cron gone1 confirmed (active: 2)',
            f'2026-11-10 10:06:00 [info] [CCD] Session {LOCAL_A} cron gone1 deleted (active: 1)',
            f'2026-11-10 10:07:00 [info] [CCD] Session {LOCAL_B} cron other confirmed (active: 1)',
            f'2026-11-10 10:30:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 136s)',
            f'2026-11-10 10:31:00 [info] [CliGovernor] at cap=10; evicting {LOCAL_B} (idle 99s) for warm spawn',
            f'2026-11-10 10:32:00 [info] [CliGovernor] at cap=10; would evict {LOCAL_B} (idle 9s) for user spawn',
            f'2026-11-09 10:32:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 9s)',
        ])+'\n')
        self.record(31,CLI_A,LOCAL_A)
        text=self.ps((31,30,2000,'03:00:00',self.chat_cmd()))   # started 09:00
        result=self.chats.snapshot(text,now=now)
        chat=result['chats'][0]
        self.assertEqual([j['id'] for j in chat['crons']],['keep1'])
        self.assertTrue(chat['crons'][0]['protects']);self.assertTrue(chat['keptAlive'])
        self.assertEqual(result['totals']['evictionsToday'],2)
        # 73 hours after the confirmation the job no longer protects the chat.
        later=now+71*3600
        text=self.ps((31,30,2000,'3-02:00:00',self.chat_cmd()))
        chat=self.chats.snapshot(text,now=later)['chats'][0]
        self.assertEqual([j['id'] for j in chat['crons']],['keep1'])
        self.assertFalse(chat['crons'][0]['protects']);self.assertFalse(chat['keptAlive'])

    def test_evictions_per_chat_and_rotated_log_is_read(self):
        now=time.mktime(time.strptime('2026-11-10 12:00:00','%Y-%m-%d %H:%M:%S'))
        self.log(f'2026-11-09 23:00:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 5s)\n','main1.log')
        self.log(f'2026-11-10 10:30:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 136s)\npartial line without newline')
        self.record(41,CLI_B,LOCAL_B)
        chat=self.chats.snapshot(self.ps((41,40,2000,'01:00',self.chat_cmd())),now=now)['chats'][0]
        self.assertEqual(chat['evictions']['today'],1)
        self.assertTrue(chat['evictions']['last'].startswith('2026-11-10'))
        # Appended lines are picked up incrementally.
        with open(self.paths['LOG_DIR']/'main.log','a') as log:log.write(f'\n2026-11-10 11:00:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 1s)\n')
        chat=self.chats.snapshot(self.ps((41,40,2000,'01:00',self.chat_cmd())),now=now)['chats'][0]
        self.assertEqual(chat['evictions']['today'],2)

    def test_live_cli_workers_are_joined_to_their_owner_chat(self):
        def worker(run,name,owner,alive=True,done=False,busy=False,parent=None):
            folder=self.paths['RUNS']/run/name;folder.mkdir(parents=True)
            (folder/'meta.json').write_text(json.dumps({'name':name,'owner':owner,'parent':parent,
                'supervisor_pid':os.getpid() if alive else 999999999}))
            (folder/'heartbeat').write_text('')   # fresh: its supervisor is alive
            (folder/'state.json').write_text(json.dumps({'in_turn':busy}))
            if done:(folder/'exit.json').write_text('{}')
        worker('r1','builder',CLI_A,busy=True);worker('r1','reviewer',CLI_A,parent='r1/builder')
        worker('r1','finished',CLI_A,done=True);worker('r2','dead',CLI_A,alive=False);worker('r2','elsewhere',CLI_B)
        self.record(51,CLI_A,LOCAL_A)
        chat=self.chats.snapshot(self.ps((51,50,2000,'01:00',self.chat_cmd())))['chats'][0]
        self.assertEqual(sorted(chat['workers']['names']),['builder','reviewer'])
        self.assertEqual(chat['workers']['busy'],1);self.assertTrue(chat['hasWorkers'])
        self.assertIn('2 CLI workers running',' '.join(chat['reasons']))

    def test_stop_sends_sigterm_to_the_verified_process_only(self):
        self.record(61,CLI_A,LOCAL_A)
        text=self.ps((60,1,500,'01:00',f'/Applications/Claude.app/Contents/Helpers/disclaimer --pgroup -- {self.chat_cmd()}'),
                     (61,60,2000,'01:00',self.chat_cmd()),
                     (71,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_B}')))
        kill=unittest.mock.Mock()
        result=self.chats.stop({'sessionId':LOCAL_A,'pid':71},ps_text=text,kill=kill,recheck=self.same(text))
        kill.assert_called_once_with(61,self.chats.signal.SIGTERM)
        self.assertEqual(result['stopped']['pid'],61)
        kill.reset_mock()
        self.chats.stop({'sessionId':LOCAL_B},ps_text=text,kill=kill,recheck=self.same(text))   # by --resume on its command line
        kill.assert_called_once_with(71,self.chats.signal.SIGTERM)

    def test_stop_refuses_wrong_binary_id_mismatch_and_missing(self):
        kill=unittest.mock.Mock()
        cases={
            'wrong binary':self.ps((81,1,2000,'01:00',f'/Users/me/.local/bin/claude --output-format stream-json --resume={CLI_A} -p')),
            'id mismatch':self.ps((82,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_A}'))),
            'missing':self.ps((83,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_B}'))),
            'app itself':self.ps((84,1,2000,'01:00',f'/Applications/Claude.app/Contents/MacOS/Claude --resume={CLI_A}')),
        }
        self.record(82,CLI_B,LOCAL_B)   # the process's own record names another chat
        for label,text in cases.items():
            with self.subTest(label),self.assertRaisesRegex(ValueError,'no running process'):
                self.chats.stop({'sessionId':LOCAL_A},ps_text=text,kill=kill,recheck=self.same(text))
        for body,message in (({'sessionId':'local_x; kill 1'},'sessionId'),({'pid':84},'sessionId'),
                             ({'sessionId':'local_cccccccc-0000-4000-8000-000000000003'},'No Claude Desktop chat')):
            with self.subTest(body),self.assertRaisesRegex(ValueError,message):
                self.chats.stop(body,ps_text=cases['missing'],kill=kill,recheck=self.same(cases['missing']))
        two=self.ps((91,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_A}')),(92,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_A}')))
        with self.assertRaisesRegex(ValueError,'refusing to guess'):
            self.chats.stop({'sessionId':LOCAL_A},ps_text=two,kill=kill,recheck=self.same(two))
        kill.assert_not_called()

    def test_bridge_stop_operation_rejects_bad_input_without_signalling(self):
        token=Path(self.temp.name)/'token';token.write_text('test-only-bridge-token-at-least-thirty-two-characters')
        with patch.dict(os.environ,{'CLAUDE_POOL_BRIDGE_TOKEN_FILE':str(token)}):
            bridge=importlib.import_module('native_bridge')
        saved=bridge.TOKEN;bridge.TOKEN=token.read_text()
        http=ThreadingHTTPServer(('127.0.0.1',0),bridge.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        try:
            with patch.object(self.chats.os,'kill') as kill,patch.object(self.chats,'run_ps',return_value=''):
                c=http_client_module.HTTPConnection(*http.server_address,timeout=3)
                c.request('POST','/chats/stop',body=json.dumps({'sessionId':LOCAL_A,'pid':1}),
                          headers={'Content-Type':'application/json','Authorization':'Bearer '+bridge.TOKEN})
                response=c.getresponse();payload=json.loads(response.read());c.close()
                self.assertEqual(response.status,400);self.assertIn('no running process',payload['error'])
                kill.assert_not_called()
        finally:
            http.shutdown();http.server_close();bridge.TOKEN=saved

    def test_log_rotation_by_rename_is_neither_lost_nor_counted_twice(self):
        now=time.mktime(time.strptime('2026-11-10 12:00:00','%Y-%m-%d %H:%M:%S'))
        line=lambda t:f'2026-11-10 {t} [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 5s)\n'
        self.log(line('10:00:00'))
        snap=lambda:self.chats.snapshot(self.ps((41,40,2000,'01:00',self.chat_cmd())),now=now)['totals']['evictionsToday']
        self.assertEqual(snap(),1)
        os.rename(self.paths['LOG_DIR']/'main.log',self.paths['LOG_DIR']/'main1.log')
        with open(self.paths['LOG_DIR']/'main1.log','a') as old:old.write(line('10:10:00'))   # written just before the switch
        self.log(line('10:20:00'))
        self.assertEqual(snap(),3)
        self.assertEqual(snap(),3)

    def test_log_truncated_then_regrown_is_parsed_again(self):
        now=time.mktime(time.strptime('2026-11-10 12:00:00','%Y-%m-%d %H:%M:%S'))
        snap=lambda:self.chats.snapshot(self.ps((41,40,2000,'01:00',self.chat_cmd())),now=now)['totals']['evictionsToday']
        path=self.paths['LOG_DIR']/'main.log'
        self.log(''.join(f'2026-11-10 10:0{i}:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 5s)\n' for i in range(3)))
        self.assertEqual(snap(),3)
        with open(path,'r+') as log:log.truncate(0)   # same inode, regrown past the old size before the next read
        self.log(''.join(f'2026-11-10 11:{i:02d}:00 [info] padding line number {i} that grows the file past its old size\n' for i in range(10))
                 +f'2026-11-10 11:30:00 [info] [CliGovernor] pressure evicting {LOCAL_B} (idle 5s)\n')
        self.assertEqual(snap(),1)

    def test_reused_supervisor_pid_does_not_count_as_a_running_worker(self):
        folder=self.paths['RUNS']/'r1'/'w';folder.mkdir(parents=True)
        meta={'name':'w','owner':CLI_A,'supervisor_pid':os.getpid()}
        (folder/'meta.json').write_text(json.dumps(meta))
        old=time.time()-60;(folder/'heartbeat').write_text('');os.utime(folder/'heartbeat',(old,old))
        with patch.object(self.chats,'process_command',return_value='/usr/bin/python3 -m unittest test_bridge'):
            self.assertFalse(self.chats.worker_running(folder,meta))   # the pid now belongs to something else
        with patch.object(self.chats,'process_command',return_value=f'python3 worker.py _supervise {folder} token'):
            self.assertTrue(self.chats.worker_running(folder,meta))
        os.utime(folder/'heartbeat')
        with patch.object(self.chats,'process_command',return_value='') as command:
            self.assertTrue(self.chats.worker_running(folder,meta));command.assert_not_called()
        (folder/'exit.json').write_text('{}')
        self.assertFalse(self.chats.worker_running(folder,meta))

    def test_two_resume_flags_are_never_linked_or_stopped(self):
        text=self.ps((95,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_A} --resume {CLI_B}')))
        chat=self.chats.snapshot(text)['chats'][0]
        self.assertIsNone(chat['sessionId']);self.assertFalse(chat['stoppable'])
        kill=unittest.mock.Mock()
        for local in (LOCAL_A,LOCAL_B):
            with self.assertRaisesRegex(ValueError,'no running process'):
                self.chats.stop({'sessionId':local},ps_text=text,kill=kill,recheck=self.same(text))
        kill.assert_not_called()

    def test_stop_rechecks_the_process_and_handles_one_that_already_exited(self):
        text=self.ps((71,1,2000,'01:00',self.chat_cmd(f'--resume={CLI_B}')))
        kill=unittest.mock.Mock()
        for changed in ((LSTART.replace('07:31','08:00'),self.chat_cmd(f'--resume={CLI_B}')),(LSTART,'/bin/sleep 100')):
            with self.subTest(changed),self.assertRaisesRegex(ValueError,'changed while stopping'):
                self.chats.stop({'sessionId':LOCAL_B},ps_text=text,kill=kill,recheck=lambda pid,c=changed:c)
        kill.assert_not_called()
        result=self.chats.stop({'sessionId':LOCAL_B},ps_text=text,kill=kill,recheck=lambda pid:(None,None))
        self.assertTrue(result['alreadyStopped']);self.assertIn('nothing was signalled',result['message']);kill.assert_not_called()
        kill.side_effect=ProcessLookupError
        result=self.chats.stop({'sessionId':LOCAL_B},ps_text=text,kill=kill,recheck=self.same(text))
        self.assertTrue(result['alreadyStopped']);self.assertIsNone(result['stopped'])

    def test_bridge_chats_listing_requires_auth_and_reports_failures(self):
        token=Path(self.temp.name)/'token';token.write_text('test-only-bridge-token-at-least-thirty-two-characters')
        with patch.dict(os.environ,{'CLAUDE_POOL_BRIDGE_TOKEN_FILE':str(token)}):
            bridge=importlib.import_module('native_bridge')
        saved=bridge.TOKEN;bridge.TOKEN=token.read_text()
        http=ThreadingHTTPServer(('127.0.0.1',0),bridge.Handler)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        def get(auth):
            c=http_client_module.HTTPConnection(*http.server_address,timeout=3)
            c.request('GET','/chats',headers={'Authorization':'Bearer '+bridge.TOKEN} if auth else {})
            response=c.getresponse();value=(response.status,json.loads(response.read()));c.close();return value
        try:
            with patch.object(self.chats,'snapshot',return_value={'chats':[]}) as snapshot:
                self.assertEqual(get(False)[0],403);snapshot.assert_not_called()
                self.assertEqual(get(True),(200,{'chats':[]}))
            with patch.object(self.chats,'snapshot',side_effect=RuntimeError('boom')):
                status,value=get(True)
                self.assertEqual(status,500);self.assertIn('could not be listed',value['error'])
        finally:
            http.shutdown();http.server_close();bridge.TOKEN=saved

    def test_client_allows_only_the_fixed_chat_operations(self):
        from bridge_client import request
        with self.assertRaises(ValueError):request('chats/kill',{'pid':1})


if __name__=='__main__':unittest.main()
