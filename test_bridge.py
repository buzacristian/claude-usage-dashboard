import http.client
import importlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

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

if __name__=='__main__':unittest.main()
