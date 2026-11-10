#!/usr/bin/env python3
"""Loopback-only macOS operations. No shell/RPC command execution surface."""
import concurrent.futures
import json
import os
from pathlib import Path
import secrets
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import activity
import chats
import server
server.NATIVE_BRIDGE = True

TOKEN = Path(os.environ['CLAUDE_POOL_BRIDGE_TOKEN_FILE']).read_text().strip()
if len(TOKEN) < 32:
    raise RuntimeError('A private bridge token is required')


def metadata():
    with server.LOCK:
        return {'management': dict(server.MANAGEMENT), 'login': dict(server.LOGIN),
                'actionBusy': server.ACTION_LOCK.locked()}


def rotate():
    if not server.ACTION_LOCK.acquire(blocking=False):
        return {'skipped': 'account-action-in-progress', 'events': []}
    try:
        if server.PAUSED_ROTATION.exists():
            return {'skipped': 'sign-in-paused', 'events': []}
        # Claude Swap uses exit 2 for staying put and 3 for a blocked fleet.
        output = server.cli([server.CSWAP, 'auto', '--once', '--json'], timeout=100,
                            allowed_return_codes=(0, 2, 3))
        events = []
        for line in output.splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                events.append({k: value[k] for k in ('event', 'ts', 'from', 'to', 'reason', 'detail', 'account') if k in value})
        if not any(event.get('event') in ('switch', 'no-switch') for event in events):
            raise ValueError('Rotation check did not return a valid decision')
        # Cached metadata can be read without invoking a command during a login.
        server.read_accounts()
        return {'events': events}
    finally:
        server.ACTION_LOCK.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def authorized(self):
        supplied = self.headers.get('Authorization', '')
        return secrets.compare_digest(supplied.encode(), ('Bearer ' + TOKEN).encode())

    def reply(self, value, status=200):
        payload = json.dumps(value).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if not self.authorized():
            self.reply({'error': 'Bridge authentication required'}, 403)
            return
        if self.path == '/health':
            self.reply({'status': 'ok', 'mode': 'macOS bridge', 'rotation': 'docker worker'})
        elif self.path == '/management':
            self.reply(metadata())
        elif self.path == '/chats':
            try:
                self.reply(chats.snapshot())
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception:
                self.reply({'error': 'Chat processes could not be listed; retry from the dashboard.'}, 500)
        else:
            self.reply({'error': 'Unknown bridge operation'}, 404)

    def do_POST(self):
        if not self.authorized():
            self.reply({'error': 'Bridge authentication required'}, 403)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 4096 or self.headers.get('Content-Type') != 'application/json':
                raise ValueError('A small JSON object is required')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError('Expected a JSON object')
            if self.path == '/accounts':
                result = server.read_accounts() if not server.ACTION_LOCK.locked() else metadata()['management']['accounts']
            elif self.path == '/cost':
                result = server.fetch_cost()
            elif self.path == '/activity':
                result = activity.scan()
            elif self.path == '/action':
                result = server.action(body)
            elif self.path == '/rotation':
                result = rotate()
            elif self.path == '/chats/stop':
                result = chats.stop(body)
            else:
                self.reply({'error': 'Unknown bridge operation'}, 404)
                return
            self.reply(result)
        except (ValueError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            self.reply({'error': str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.reply({'error': 'The native operation failed; retry from the dashboard.'}, 500)


if __name__ == '__main__':
    if server.PAUSED_ROTATION.exists():
        server.resume_auto(True)
    threading.Thread(target=server.read_accounts, daemon=True).start()
    print('Claude Pool native bridge: 127.0.0.1:8082', flush=True)
    ThreadingHTTPServer(('127.0.0.1', 8082), Handler).serve_forever()
