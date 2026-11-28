#!/usr/bin/env python3
"""Local usage dashboard. Reads CodexBar and Claude Swap; never exposes credentials."""
import concurrent.futures
import datetime as dt
import hashlib
import json
import mimetypes
import os
import re
import secrets
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / 'frontend' / 'dist'
STATIC = FRONTEND if (FRONTEND / 'index.html').is_file() else ROOT / 'public'
UI_VERSION = hashlib.sha256((STATIC / 'index.html').read_bytes()).hexdigest()[:12]
REMOTE_BRIDGE = bool(os.environ.get('CLAUDE_POOL_BRIDGE_URL'))
NATIVE_BRIDGE = os.environ.get('CLAUDE_POOL_NATIVE_BRIDGE') == '1'
RUNTIME = os.environ.get('CLAUDE_POOL_RUNTIME', 'native')
# Windows runs natively, without Docker or the macOS bridge (see README "Windows").
WINDOWS = sys.platform == 'win32'
# Windows uses the laptop's own Claude config folder. CLAUDE_CONFIG_DIR is passed on only when it was
# already set: setting it moves .claude.json from the home folder into the config folder.
CONFIG_DIR_ENV = (os.environ.get('CLAUDE_CONFIG_DIR') or None) if WINDOWS else None
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)  # no console flashes from a hidden server

def private(path, mode=0o600):
    """chmod; Windows can only toggle read-only there, so it must never fail the caller."""
    try:
        os.chmod(path, mode)
    except OSError:
        if not WINDOWS:
            raise

def default_data():
    if WINDOWS:
        return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local') / 'claude-usage-dashboard'
    return Path.home() / '.local/share/claude-usage-dashboard'

DATA = Path(os.environ.get('CLAUDE_POOL_DATA_DIR', str(default_data())))
DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
private(DATA, 0o700)
DB = DATA / 'history.sqlite3'
LOCK = threading.Lock()
ACTION_LOCK = threading.Lock()
CSRF = secrets.token_urlsafe(32)
if WINDOWS:
    # Claude Swap runs through pool_launcher.py with Claude Swap's own Python (version check, 429 trust
    # patch, live usage), never as plain cswap. cli() inserts the launcher after this interpreter.
    UV_TOOLS = Path(os.environ.get('UV_TOOL_DIR') or Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming') / 'uv' / 'tools')
    CSWAP = str(UV_TOOLS / 'claude-swap' / 'Scripts' / 'python.exe')
    LAUNCHER = str(ROOT / 'pool_launcher.py')
    CLAUDE = shutil.which('claude') or str(Path.home() / '.local/bin/claude.exe')
    POOL = Path(CONFIG_DIR_ENV) if CONFIG_DIR_ENV else Path.home() / '.claude'
else:
    CSWAP = str(Path.home() / '.local/bin/cswap-pool')
    CLAUDE = str(Path.home() / '.local/bin/claude')
    POOL = Path.home() / '.claude-cli-pool'
ROLE_FILE = DATA / 'pool-roles.json'
AUTO_LABEL = 'com.fluks.claude-swap-auto'
MANAGEMENT = {'accounts': [], 'error': None}
LOGIN = {'status': 'idle', 'message': '', 'url': None}
LOGIN_PROCESS = None
LOGIN_CANCEL = threading.Event()
PAUSED_ROTATION = DATA / 'rotation-paused.json'
STOP = threading.Event()
ROTATION_STOP = threading.Event()
STATE = {'cost': None, 'activity': None, 'errors': {}, 'refreshing': True, 'updatedAt': None}
CACHE = DATA / 'last-good.json'
if CACHE.exists():
    try:
        STATE.update(json.loads(CACHE.read_text()))
        STATE['refreshing'] = True
    except (ValueError, OSError):
        pass

class ClosingConnection(sqlite3.Connection):
    """`with db() as con:` also closes on Windows, where an open file cannot be replaced or removed."""
    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            self.close()

def db():
    con = sqlite3.connect(DB, timeout=10, factory=ClosingConnection if WINDOWS else sqlite3.Connection)
    con.execute('CREATE TABLE IF NOT EXISTS samples (bucket INTEGER, account TEXT, label TEXT, session REAL, weekly REAL, observed TEXT, PRIMARY KEY(bucket,account))')
    con.execute('CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, stamp TEXT, payload TEXT)')
    return con

db().close()  # closed at once: Windows cannot remove or replace a file that is still open
private(DB)

def fetch_activity():
    if REMOTE_BRIDGE:
        from bridge_client import request
        return request('activity', timeout=110)
    import activity
    return activity.scan()

def fetch_chats():
    """Desktop chat processes; only the native bridge can see them."""
    try:
        if REMOTE_BRIDGE:
            from bridge_client import request
            return request('chats', timeout=20), 200
        import chats
        return chats.snapshot(), 200
    except ValueError as exc:
        return {'error': str(exc)}, 502
    except Exception:
        return {'error': 'Chat processes could not be listed; retrying automatically.'}, 502

def stop_chat(body):
    if REMOTE_BRIDGE:
        from bridge_client import request
        return request('chats/stop', body, timeout=20)
    import chats
    return chats.stop(body)

def fetch_cost():
    if REMOTE_BRIDGE:
        from bridge_client import request
        return request('cost', timeout=110)
    # Cost reads local transcripts only. Use the original history root because
    # CodexBar's scanner does not follow the pool's shared projects symlink.
    env = dict(os.environ)
    for key in ('CLAUDE_CONFIG_DIR', 'CLAUDE_SECURESTORAGE_CONFIG_DIR',
                'CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY',
                'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL'):
        env.pop(key, None)
    result = subprocess.run([str(Path.home() / '.local/bin/codexbar'),
                             'cost', '--provider', 'claude', '--format', 'json'],
                            capture_output=True, text=True, timeout=90, env=env)
    if result.returncode:
        raise ValueError('Local transcript history scan failed')
    return json.loads(result.stdout)

def windows_env():
    """Child environment on Windows: no inherited credential overrides, the laptop's config folder."""
    env = dict(os.environ)
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_OAUTH_TOKEN',
                'CLAUDE_CONFIG_DIR', 'CLAUDE_SECURESTORAGE_CONFIG_DIR'):
        env.pop(key, None)
    if CONFIG_DIR_ENV:
        env['CLAUDE_CONFIG_DIR'] = CONFIG_DIR_ENV
    env['PATH'] = str(Path.home() / '.local/bin') + os.pathsep + os.environ.get('PATH', '')
    env['PYTHONUTF8'] = '1'  # Claude Swap prints box-drawing characters; a cp1252 pipe would reject them
    return env

def windows_command(args):
    """Fixed argument list; Claude Swap always goes through the launcher with its own Python."""
    args = list(args)
    if args and args[0] == CSWAP:
        args = [CSWAP, LAUNCHER, *args[1:]]
    return args

def cli(args, timeout=35, input_text=None, allowed_return_codes=(0,)):
    if WINDOWS:
        result = subprocess.run(windows_command(args), input=input_text, capture_output=True, text=True,
                                encoding='utf-8', errors='replace', timeout=timeout, cwd=Path.home(),
                                env=windows_env(), creationflags=NO_WINDOW)
        if result.returncode not in allowed_return_codes:
            message = (result.stderr or result.stdout or 'Command failed').strip()
            message = re.sub(r'sk-ant-\S+|Bearer\s+\S+', '[redacted]', message)
            raise ValueError(message[-1200:])
        return result.stdout
    env = dict(os.environ)
    env['PATH'] = str(Path.home() / '.local/bin') + ':/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CONFIG_DIR'):
        env.pop(key, None)
    env.pop('CLAUDE_SECURESTORAGE_CONFIG_DIR', None)
    env['CLAUDE_CONFIG_DIR'] = str(POOL)
    result = subprocess.run(args, input=input_text, capture_output=True, text=True,
                            timeout=timeout, cwd=Path.home(), env=env)
    if result.returncode not in allowed_return_codes:
        message = (result.stderr or result.stdout or 'Command failed').strip()
        message = re.sub(r'sk-ant-\S+|Bearer\s+\S+', '[redacted]', message)
        raise ValueError(message[-1200:])
    return result.stdout

def read_accounts():
    if REMOTE_BRIDGE:
        from bridge_client import request
        rows = request('accounts')
        with LOCK:
            MANAGEMENT.update(accounts=rows, error=None)
        return rows
    value = json.loads(cli([CSWAP, 'list', '--json']))
    if value.get('schemaVersion') != 1 or not isinstance(value.get('accounts'), list):
        raise ValueError('Unexpected Claude Swap account response')
    # The CLI JSON contract contains usage metadata, not stored credentials.
    roles = json.loads(ROLE_FILE.read_text()) if ROLE_FILE.exists() else {}
    checks = usage_checks()
    for row in value['accounts']:
        row['planRole'] = roles.get(role_key(row))
        row.update(checks.get(str(row.get('number')), {}))
    with LOCK:
        MANAGEMENT.update(accounts=value['accounts'], error=None)
    return value['accounts']

def usage_checks():
    # Claude Swap keeps quota-check failures in its cache, not in `list --json`.
    try:
        cache = json.loads((Path.home() / '.claude-swap-backup/cache/usage.json').read_text())
    except (OSError, ValueError):
        return {}
    result = {}
    for number, entry in (cache.get('accounts') or {}).items():
        if not isinstance(entry, dict) or not entry.get('consecutiveFailures') or not entry.get('lastError'):
            continue
        retry = entry.get('backoffUntil')
        result[number] = {'usageCheckError': str(entry['lastError'])[:40],
                          'usageCheckRetryAt': dt.datetime.fromtimestamp(retry, dt.timezone.utc).isoformat() if isinstance(retry, (int, float)) else None}
    return result

def role_key(row):
    return row.get('email', '') + '|' + row.get('organizationUuid', '')

def assign_role(row, role):
    if role not in ('max', 'ultra'):
        raise ValueError('Choose Max or Ultra for this CLI pool account.')
    cli([CSWAP, 'priority', str(row['number']), '100' if role == 'max' else '0'])
    roles = json.loads(ROLE_FILE.read_text()) if ROLE_FILE.exists() else {}
    roles[role_key(row)] = role
    temp = ROLE_FILE.with_suffix('.tmp')
    temp.write_text(json.dumps(roles, indent=2))
    private(temp)
    temp.replace(ROLE_FILE)

def auto_running():
    if NATIVE_BRIDGE or WINDOWS:
        # Windows: rotation is the server's own thread, paused with the marker instead of launchctl.
        return True
    result = subprocess.run(['/bin/launchctl', 'print', f'gui/{os.getuid()}/{AUTO_LABEL}'],
                            capture_output=True, timeout=10)
    return result.returncode == 0

def pause_auto():
    if NATIVE_BRIDGE or WINDOWS:
        PAUSED_ROTATION.write_text('{"resume":true}')
        private(PAUSED_ROTATION)
        return True
    running = auto_running()
    if running:
        PAUSED_ROTATION.write_text('{"resume":true}')
        private(PAUSED_ROTATION)
        try:
            subprocess.run(['/bin/launchctl', 'bootout', f'gui/{os.getuid()}/{AUTO_LABEL}'],
                           capture_output=True, timeout=10, check=True)
        except Exception:
            PAUSED_ROTATION.unlink(missing_ok=True)
            raise
    return running

def resume_auto(was_running):
    if NATIVE_BRIDGE or WINDOWS:
        PAUSED_ROTATION.unlink(missing_ok=True)
        return
    if was_running and not auto_running():
        subprocess.run(['/bin/launchctl', 'bootstrap', f'gui/{os.getuid()}',
                        str(Path.home() / 'Library/LaunchAgents' / (AUTO_LABEL + '.plist'))],
                       capture_output=True, timeout=10, check=True)
    if was_running:
        PAUSED_ROTATION.unlink(missing_ok=True)

# Official Claude authorization links only. The Windows CLI (2.1.x) prints the claude.com one.
LOGIN_URL_PREFIXES = ('https://claude.ai/oauth/authorize?',) + (('https://claude.com/cai/oauth/authorize?',) if WINDOWS else ())

def login_worker(target, alias, plan_role=None, expected_email=None):
    global LOGIN_PROCESS
    was_running = False
    try:
        rows = read_accounts()
        wanted = next((row for row in rows if row['number'] == target), None) if target else None
        if target and wanted is None:
            raise ValueError('This saved account no longer exists.')
        if not target and expected_email and any(row['email'].casefold() == expected_email.casefold() for row in rows):
            raise ValueError('This email is already connected. Use Manage account → Sign in again to refresh it.')
        if alias and any(row.get('alias') == alias and row['number'] != target for row in rows):
            raise ValueError('This display name is already used. Choose another name or leave it blank.')
        was_running = pause_auto()
        if LOGIN_CANCEL.is_set():
            return
        args = [CLAUDE, 'auth', 'login', '--claudeai']
        if wanted or expected_email:
            args += ['--email', wanted['email'] if wanted else expected_email]
        if WINDOWS:
            # The unmodified CLI opens the default browser itself; its fallback link is shown as on the Mac.
            env = windows_env()
            extra = {'encoding': 'utf-8', 'errors': 'replace', 'creationflags': NO_WINDOW}
        else:
            env = dict(os.environ, PATH=str(Path.home() / '.local/bin') + ':/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin')
            for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CONFIG_DIR'):
                env.pop(key, None)
            env.pop('CLAUDE_SECURESTORAGE_CONFIG_DIR', None)
            env['CLAUDE_CONFIG_DIR'] = str(POOL)
            extra = {}
        with LOCK:
            LOGIN.update(status='waiting', message='Choose and authorize the Claude account in your browser. Automatic rotation is paused during sign-in.')
        process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, cwd=Path.home(), env=env, **extra)
        LOGIN_PROCESS = process
        if LOGIN_CANCEL.is_set():
            process.terminate()
        # Bounded login lifetime; output stays in memory and is never logged or returned raw.
        timer = threading.Timer(300, process.terminate)
        timer.start()
        try:
            for line in process.stdout:
                for url in re.findall(r'https://[^\s\x1b]+', line):
                    if url.startswith(LOGIN_URL_PREFIXES):
                        with LOCK:
                            LOGIN['url'] = url
            code = process.wait()
        finally:
            timer.cancel()
        if LOGIN_CANCEL.is_set():
            return
        if code:
            raise ValueError('Claude sign-in did not complete. Try again; sign-in expires after five minutes.')
        with LOCK:
            LOGIN.update(status='saving', message='Claude sign-in completed. Verifying the account and saving its login…', url=None)
        auth = json.loads(cli([CLAUDE, 'auth', 'status']))
        if not auth.get('loggedIn') or auth.get('authMethod') != 'claude.ai':
            raise ValueError('No Claude subscription login was found after sign-in.')
        if wanted and (auth.get('email') != wanted['email'] or auth.get('orgId') != wanted.get('organizationUuid')):
            raise ValueError('You signed into a different account or organization. Its login is now active, but the saved account was not replaced. Use Connect account to save this login.')
        if expected_email and auth.get('email', '').casefold() != expected_email.casefold():
            raise ValueError(f"Claude signed into {auth.get('email', 'another account')}, but you requested {expected_email}. No saved account was changed. Retry and choose the requested account in Claude's browser sign-in.")
        before = read_accounts()
        if not target and any(row['email'].casefold() == auth.get('email', '').casefold() for row in before):
            raise ValueError('Claude signed into an account that is already connected. No saved account was changed. Choose a different account in the browser, or use Manage account → Sign in again.')
        save_slot = target or max((row['number'] for row in before), default=0) + 1
        args = [CSWAP, 'add']
        args += ['--slot', str(save_slot)]
        if alias:
            args += ['--alias', alias]
        if LOGIN_CANCEL.is_set():
            return
        # Replacing a known slot may ask for confirmation; the user requested this refresh.
        cli(args, timeout=45, input_text='y\n' if target else 'n\n')
        saved = read_accounts()
        current = next((row for row in saved if row['email'] == auth.get('email') and row.get('organizationUuid') == auth.get('orgId')), None)
        if not current or current['number'] != save_slot or any(
                not any(row['number'] == old['number'] and role_key(row) == role_key(old) for row in saved)
                for old in before if old['number'] != target):
            raise ValueError('Saved account verification failed. Check the account list before trying again.')
        role = plan_role or (wanted or {}).get('planRole')
        if current and role:
            assign_role(current, role)
            read_accounts()
        with LOCK:
            LOGIN.update(status='complete', message=f"Saved {auth.get('email', 'Claude account')}. Automatic rotation will resume.", url=None)
        STOP.set()
    except Exception as exc:
        with LOCK:
            if not LOGIN_CANCEL.is_set():
                LOGIN.update(status='error', message=str(exc), url=None)
    finally:
        LOGIN_PROCESS = None
        try:
            resume_auto(was_running)
        except Exception:
            with LOCK:
                LOGIN.update(status='error', message='Account setup ended, but automatic rotation could not restart. Restart the rotation service from Terminal.', url=None)
        ACTION_LOCK.release()

def validate_alias(value):
    if not isinstance(value, str) or len(value) > 40 or (value and (not re.fullmatch(r'[a-zA-Z0-9_.-]+', value) or value.isdigit())):
        raise ValueError('Use up to 40 letters, numbers, dots, hyphens, or underscores; the name cannot be only numbers.')
    return value

def action(body):
    global LOGIN_PROCESS
    kind = body.get('action')
    if kind == 'cancel-login':
        with LOCK:
            if LOGIN['status'] not in ('starting', 'waiting'):
                raise ValueError('No sign-in is currently running.')
            LOGIN.update(status='cancelled', message='Sign-in cancelled. Any login already completed in Claude stays active.', url=None)
            LOGIN_CANCEL.set()
        process = LOGIN_PROCESS
        if process:
            process.terminate()
        return {'message': 'Cancelling sign-in…'}
    if kind not in ('connect', 'reauth', 'rename', 'switch', 'enable', 'disable', 'remove', 'plan'):
        raise ValueError('Unknown account action')
    slot = body.get('slot')
    if kind != 'connect' and (type(slot) is not int or not 1 <= slot <= 10000):
        raise ValueError('A valid saved account number is required')
    alias = validate_alias(body.get('alias', ''))
    plan_role = body.get('planRole')
    if kind in ('connect', 'plan') and plan_role not in ('max', 'ultra'):
        raise ValueError('Choose whether this account is Max or Ultra.')
    expected_email = body.get('email', '').strip() if isinstance(body.get('email', ''), str) else ''
    if kind == 'connect' and (len(expected_email) > 254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', expected_email)):
        raise ValueError('Enter the email address of the account you want to connect.')
    if kind == 'remove' and body.get('confirmed') is not True:
        raise ValueError('Confirm removal of the saved login first')
    if not ACTION_LOCK.acquire(blocking=False):
        raise ValueError('Another account action is still running. Finish or cancel sign-in first.')
    if kind in ('connect', 'reauth'):
        LOGIN_CANCEL.clear()
        with LOCK:
            LOGIN.update(status='starting', message='Opening Claude sign-in…', url=None)
        threading.Thread(target=login_worker, args=(slot if kind == 'reauth' else None, alias, plan_role, expected_email if kind == 'connect' else None), daemon=True).start()
        return {'message': 'Claude sign-in is starting.'}
    was_running = False
    recorded_event = None
    try:
        rows = read_accounts()
        row = next((row for row in rows if row['number'] == slot), None)
        if row is None:
            raise ValueError('This account no longer exists. Refresh the dashboard.')
        was_running = pause_auto()
        before = next((r for r in rows if r.get('active')), None)
        if kind == 'plan':
            assign_role(row, plan_role)
            read_accounts()
            STOP.set()
            return {'message': 'CLI pool preference saved: Max accounts first, Ultra as fallback.'}
        elif kind == 'rename':
            args = [CSWAP, 'alias', str(slot)] + ([alias] if alias else ['--unset'])
        elif kind == 'switch':
            args = [CSWAP, 'switch', str(slot), '--json']
        else:
            args = [CSWAP, kind, str(slot)]
        cli(args, input_text='y\n' if kind == 'remove' else None)
        after = read_accounts()
        if kind == 'switch':
            selected = next((r for r in after if r.get('active')), None)
            if not selected or selected['number'] != slot:
                raise ValueError('Claude Swap did not activate the requested account.')
            if not before or before['number'] != slot:
                event = {'event':'switch', 'ts':dt.datetime.now(dt.timezone.utc).isoformat(),
                         'from': {'number':before['number'], 'email':before['email']} if before else None,
                         'to': {'number':selected['number'], 'email':selected['email']}, 'reason':'dashboard'}
                payload = json.dumps(event, sort_keys=True)
                recorded_event = event
                with db() as con:
                    con.execute('INSERT OR IGNORE INTO events VALUES(?,?,?)', (hashlib.sha256(payload.encode()).hexdigest(),event['ts'],payload))
        STOP.set()
        result = {'message': {'rename':'Account name updated.', 'switch':'Account switched. Running Claude sessions may take about 30 seconds to pick it up.', 'remove':'Saved login removed. The Claude account and subscription are unchanged.', 'enable':'Account included in automatic rotation.', 'disable':'Account excluded from automatic rotation.'}[kind]}
        if recorded_event:
            result['event'] = recorded_event
        return result
    finally:
        try:
            resume_auto(was_running)
        finally:
            ACTION_LOCK.release()

def rotation_log():
    default = DATA / 'rotation.jsonl' if WINDOWS else Path.home() / 'Library/Logs/com.fluks.claude-swap-auto.log'
    return Path(os.environ.get('CLAUDE_POOL_ROTATION_LOG', str(default)))

def rotate():
    """One rotation decision. Windows runs this in-process, as the Mac's bridge does (native_bridge.rotate)."""
    if not ACTION_LOCK.acquire(blocking=False):
        return {'skipped': 'account-action-in-progress', 'events': []}
    try:
        if PAUSED_ROTATION.exists():
            return {'skipped': 'sign-in-paused', 'events': []}
        # Claude Swap uses exit 2 for staying put and 3 for a blocked fleet.
        output = cli([CSWAP, 'auto', '--once', '--json'], timeout=100, allowed_return_codes=(0, 2, 3))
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
        read_accounts()
        return {'events': events}
    finally:
        ACTION_LOCK.release()

def heartbeat(kind, state='ok', error=None):
    payload = {'time': time.time(), 'state': state}
    if error:
        payload['error'] = error
    path = DATA / (kind + '-heartbeat.json')
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload))
    private(tmp)
    tmp.replace(path)

def rotation_worker():
    """Windows: the Mac's Docker rotation worker (workers.py) as a server thread. Nothing else rotates."""
    failures = 0
    while not ROTATION_STOP.is_set():
        try:
            result = rotate()
            log = rotation_log()
            with log.open('a', encoding='utf-8') as stream:
                for event in result.get('events', []):
                    stream.write(json.dumps(event) + '\n')
            private(log)
            heartbeat('rotation')
            print(json.dumps({'worker': 'rotation', 'at': dt.datetime.now(dt.timezone.utc).isoformat(), **result}), flush=True)
            failures = 0
        except Exception as exc:
            failures += 1
            try:
                heartbeat('rotation', 'retrying', str(exc)[:300])
            except OSError:
                pass
            print(json.dumps({'worker': 'rotation', 'event': 'retry', 'error': str(exc)[:300], 'failures': failures}), flush=True)
        ROTATION_STOP.wait(60 if not failures else 20)

def record(accounts):
    # Quota readings come from Claude Swap, the only client that checks Anthropic's
    # rate-limited usage endpoint. Polling it from a second tool used up the active account's budget.
    now = time.time()
    with db() as con:
        for account in accounts or []:
            # Store source time, not polling time: cached readings are not new samples.
            observed = account.get('usageFetchedAt')
            usage = account.get('usage')
            if not observed or not isinstance(usage, dict) or account.get('usageStatus') != 'ok':
                continue
            try:
                stamp = dt.datetime.fromisoformat(observed.replace('Z', '+00:00')).timestamp()
            except ValueError:
                continue
            email = account.get('email', '')
            # Same identity as the earlier CodexBar-sourced rows ('claude-swap:<slot>'), so history continues.
            identity = hashlib.sha256(f"claude-swap:{account.get('number')}:{email}".encode()).hexdigest()[:20]
            con.execute('INSERT OR REPLACE INTO samples VALUES(?,?,?,?,?,?)',
                        (int(stamp // 300) * 300, identity, account.get('alias') or email, (usage.get('fiveHour') or {}).get('pct'), (usage.get('sevenDay') or {}).get('pct'), observed))
        log = rotation_log()
        if log.exists():
            # A bounded tail keeps refresh inexpensive as the service log grows.
            with log.open('rb') as f:
                size = f.seek(0, 2)
                f.seek(max(0, size - 2_000_000))
                lines = f.read().decode('utf8', 'replace').splitlines()
            for line in lines:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get('event') in ('switch', 'account-quarantined', 'all-exhausted'):
                    # Keep only operational metadata, never raw credentials or transcripts.
                    safe = {k: event[k] for k in ('event', 'ts', 'from', 'to', 'reason', 'detail', 'account') if k in event}
                    payload = json.dumps(safe, sort_keys=True)
                    con.execute('INSERT OR IGNORE INTO events VALUES(?,?,?)', (hashlib.sha256(payload.encode()).hexdigest(), safe.get('ts', ''), payload))
        con.execute('DELETE FROM samples WHERE bucket < ?', (now - 30 * 86400,))

def refresh():
    with LOCK:
        STATE['refreshing'] = True
    results, errors = {}, {}
    if not ACTION_LOCK.locked():
        try:
            read_accounts()
        except Exception as exc:
            with LOCK:
                MANAGEMENT['error'] = str(exc)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        # CodexBar (cost history) is macOS-only; Windows charts use the local transcript scan alone.
        jobs = {pool.submit(fetch_activity): 'activity'} if WINDOWS else \
            {pool.submit(fetch_cost): 'cost', pool.submit(fetch_activity): 'activity'}
        for job in concurrent.futures.as_completed(jobs):
            name = jobs[job]
            try:
                value = job.result()
                if name == 'cost':
                    value = next((row for row in value if row.get('provider') == 'claude'), None)
                    if value is None:
                        raise ValueError('Claude history was not returned')
                results[name] = value
            except Exception as exc:
                errors[name] = str(exc)
    try:
        with LOCK:
            accounts = list(MANAGEMENT['accounts'])
        record(accounts)
    except Exception as exc:
        errors['history'] = str(exc)
    with LOCK:
        STATE.update(results)
        STATE['errors'] = errors
        STATE['refreshing'] = False
        STATE['management'] = dict(MANAGEMENT)
        if results:
            STATE['updatedAt'] = dt.datetime.now(dt.timezone.utc).isoformat()
        tmp = CACHE.with_suffix('.tmp')
        tmp.write_text(json.dumps(STATE))
        private(tmp)
        tmp.replace(CACHE)

def poll():
    while True:
        refresh()
        STOP.wait(60)
        STOP.clear()

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.headers.get('Host') not in ('127.0.0.1:8080', 'localhost:8080'):
            self.send_error(403)
            return
        path = self.path.split('?', 1)[0]
        if path == '/api/data':
            with LOCK:
                result = dict(STATE)
                result['management'] = dict(MANAGEMENT)
                result['login'] = dict(LOGIN)
                result['actionBusy'] = ACTION_LOCK.locked()
                result['csrf'] = CSRF
                result['uiVersion'] = UI_VERSION
                result['platform'] = sys.platform  # 'win32' hides the Chats view and cost figures
            if REMOTE_BRIDGE:
                # The collector owns the cache; the web process only reads it.
                if CACHE.exists():
                    try:
                        result.update(json.loads(CACHE.read_text()))
                    except (ValueError, OSError):
                        pass
                from bridge_client import request
                try:
                    result.update(request('management', timeout=8))
                except ValueError as exc:
                    result['errors'] = dict(result.get('errors', {}), bridge=str(exc))
                result['csrf'], result['uiVersion'] = CSRF, UI_VERSION
            with db() as con:
                result['samples'] = [dict(zip(('timestamp', 'account', 'label', 'session', 'weekly', 'observed'), row)) for row in con.execute('SELECT * FROM samples ORDER BY bucket')]
                result['events'] = [json.loads(row[0]) for row in con.execute('SELECT payload FROM events ORDER BY stamp DESC LIMIT 100')]
            content, mime = json.dumps(result).encode(), 'application/json'
        elif path == '/api/chats' and not WINDOWS:  # Chats reads macOS processes; hidden on Windows
            result, status = fetch_chats()
            content = json.dumps(result).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(content)
            return
        elif path == '/health':
            content, mime = b'{"status":"ok"}', 'application/json'
        elif path in ('/', '/app.js', '/style.css'):
            file = STATIC / 'index.html' if path == '/' else ROOT / 'public' / path[1:]
            content = file.read_bytes()
            if path == '/':
                content = content.replace(b'__UI_VERSION__', UI_VERSION.encode())
            mime = {'/': 'text/html', '/app.js': 'application/javascript', '/style.css': 'text/css'}[path]
        elif re.fullmatch(r'/assets/[A-Za-z0-9._-]+\.(?:js|css|woff2|svg)', path):
            file = STATIC / path.lstrip('/')
            if not file.is_file():
                self.send_error(404)
                return
            content = file.read_bytes()
            mime = mimetypes.guess_type(str(file))[0] or 'application/octet-stream'
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        allowed = ('127.0.0.1:8080', 'localhost:8080')
        host = self.headers.get('Host')
        if host not in allowed or self.headers.get('Origin') != 'http://' + host or not secrets.compare_digest(self.headers.get('X-Dashboard-Token', ''), CSRF):
            self.send_error(403)
            return
        if self.path not in (('/api/accounts/action',) if WINDOWS else ('/api/accounts/action', '/api/chats/stop')):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 4096 or self.headers.get('Content-Type') != 'application/json':
                raise ValueError('A small JSON request is required')
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError('Expected an account action object')
            if self.path == '/api/chats/stop':
                result = stop_chat({'sessionId': body.get('sessionId')})
            elif REMOTE_BRIDGE:
                from bridge_client import request
                result = request('action', body, timeout=110)
                if result.get('event'):
                    event = result['event']
                    payload = json.dumps(event, sort_keys=True)
                    with db() as con:
                        con.execute('INSERT OR IGNORE INTO events VALUES(?,?,?)',
                                    (hashlib.sha256(payload.encode()).hexdigest(), event['ts'], payload))
            else:
                result = action(body)
            status = 200
        except (ValueError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
            result, status = {'error': str(exc)}, 400
        except Exception:
            result, status = {'error': 'Stopping the chat failed. Refresh and try again.' if self.path == '/api/chats/stop'
                              else 'Account action failed. Refresh and try again.'}, 500
        payload = json.dumps(result).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(payload)

class LocalServer(ThreadingHTTPServer):
    """On Windows SO_REUSEADDR would let a second copy share the port and rotate twice. A plain bind refuses a
    second copy (and an SO_REUSEADDR hijack) but, unlike SO_EXCLUSIVEADDRUSE, still binds while closed
    connections from the previous run sit in TIME_WAIT, so a restart works at once."""
    if WINDOWS:
        allow_reuse_address = False

def windows_log():
    """pythonw has no console: write output to the data folder, keeping one previous log."""
    if sys.stdout is not None and sys.stderr is not None:
        return  # started from a terminal
    log = DATA / 'server.log'
    try:
        if log.exists() and log.stat().st_size > 5_000_000:
            log.replace(DATA / 'server.log.1')
    except OSError:
        pass
    stream = open(log, 'a', encoding='utf-8', buffering=1)
    sys.stdout = sys.stderr = stream

def serve_windows():
    windows_log()
    # Bind first: a second copy stops here, before it could start a second rotation thread.
    http = LocalServer(('127.0.0.1', 8080), Handler)
    if PAUSED_ROTATION.exists():
        resume_auto(True)  # a sign-in interrupted by a restart
    threading.Thread(target=poll, daemon=True).start()
    threading.Thread(target=rotation_worker, daemon=True).start()
    print(f'{dt.datetime.now().isoformat(timespec="seconds")} Claude usage dashboard (Windows, pid {os.getpid()}): http://127.0.0.1:8080', flush=True)
    http.serve_forever()

if __name__ == '__main__' and WINDOWS:
    serve_windows()
elif __name__ == '__main__':
    if not REMOTE_BRIDGE and PAUSED_ROTATION.exists():
        resume_auto(True)
    if RUNTIME == 'native':
        threading.Thread(target=poll, daemon=True).start()
    print('Claude usage dashboard: http://127.0.0.1:8080', flush=True)
    ThreadingHTTPServer(('0.0.0.0' if REMOTE_BRIDGE else '127.0.0.1', 8080), Handler).serve_forever()
