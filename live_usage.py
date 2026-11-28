"""Read an account's real 5-hour and 7-day usage from a tiny Claude Code call.

Anthropic's usage endpoint sometimes refuses an account with HTTP 429 for an hour or more while the account
itself still works. Claude Code reports the same windows in a rate_limit_event on every turn, so while a block
lasts this asks a one-token Haiku turn instead of the endpoint (about $0.0002, about 1 second).
"""
import datetime as dt
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time

_logger = logging.getLogger('claude-swap')  # Claude Swap's own logger: setup_logging gives it the log file
_lock = threading.Lock()  # usage fetches run in a thread pool
_DROPPED_ENV = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'CLAUDE_SECURESTORAGE_CONFIG_DIR',
                'CLAUDE_CODE_PLUGIN_DIRS', 'CLAUDE_CODE_PLUGIN_DIR_WATCH')
_ARGS = ('-p', '.', '--model', 'haiku', '--output-format', 'stream-json', '--verbose', '--max-turns', '1', '--tools', '',
         '--setting-sources', '', '--strict-mcp-config', '--no-session-persistence', '--system-prompt', '.')
_WINDOWS = ('five_hour', 'seven_day')
TIMEOUT_S = 20


def _window(utilization, resets_at):
    if isinstance(utilization, bool) or not isinstance(utilization, (int, float)):
        return None
    window = {'utilization': round(utilization * 100, 2)}
    if isinstance(resets_at, (int, float)) and not isinstance(resets_at, bool) and resets_at > 0:
        window['resets_at'] = dt.datetime.fromtimestamp(resets_at, dt.timezone.utc).isoformat()
    return window


def parse_windows(stdout):
    """Raw {"five_hour": {...}, "seven_day": {...}} from the last rate_limit_event, or None."""
    info = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type') == 'rate_limit_event' and isinstance(event.get('rate_limit_info'), dict):
            info = event['rate_limit_info']
    if info is None:
        return None
    windows = {}
    unified = info.get('unifiedWindows')
    if isinstance(unified, dict):
        for key in _WINDOWS:
            raw = unified.get(key)
            window = _window(raw.get('utilization'), raw.get('resetsAt')) if isinstance(raw, dict) else None
            if window:
                windows[key] = window
    elif info.get('rateLimitType') in _WINDOWS:
        window = _window(info.get('utilization'), info.get('resetsAt'))
        if window:
            windows[info['rateLimitType']] = window
    return windows or None


def claude_binary():
    if sys.platform == 'win32':
        # Windows: wherever PATH finds it (the native installer uses %USERPROFILE%\.local\bin\claude.exe).
        return shutil.which('claude') or str(Path.home() / '.local/bin/claude.exe')
    return str(Path.home() / '.local/bin/claude')


def read_live_usage(access_token):
    """Claude Swap's usage dict for this token, read from one real Claude Code turn, or None."""
    from claude_swap import oauth
    env = {key: value for key, value in os.environ.items() if key not in _DROPPED_ENV}
    scratch = tempfile.mkdtemp(prefix='cswap-live-usage-')
    env['CLAUDE_CONFIG_DIR'] = scratch
    env['CLAUDE_CODE_OAUTH_TOKEN'] = access_token  # env only: never argv, never logged
    extra = {'encoding': 'utf-8', 'creationflags': subprocess.CREATE_NO_WINDOW} if sys.platform == 'win32' else {}
    try:
        done = subprocess.run([claude_binary(), *_ARGS], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors='replace', timeout=TIMEOUT_S, cwd=scratch, env=env,
                              **extra)
        # The event still arrives on some error exits, so the exit code is ignored.
        windows = parse_windows(done.stdout or '')
        return oauth.build_usage_result(windows) if windows else None
    except Exception as e:  # timeout, missing binary, bad output: all mean "no reading"
        _logger.debug('Live usage read failed: %s', type(e).__name__)
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def blocks_path():
    if sys.platform == 'win32':
        # Windows: the laptop's own Claude config folder instead of the Mac's ~/.claude-cli-pool.
        return Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude') / 'usage-blocks.json'
    return Path.home() / '.claude-cli-pool' / 'usage-blocks.json'


def read_blocks():
    """Account number -> block deadline (epoch seconds). Unreadable or corrupt counts as empty."""
    try:
        data = json.loads(blocks_path().read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}


def _write_blocks(blocks):
    path = blocks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.usage-blocks.', dir=path.parent)  # mkstemp creates it 0600
    try:
        with os.fdopen(fd, 'w') as out:
            json.dump(blocks, out)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _set_block(account, deadline):
    with _lock:
        blocks = read_blocks()
        if deadline is None and account not in blocks:
            return
        if deadline is None:
            del blocks[account]
        else:
            blocks[account] = deadline
        try:
            _write_blocks(blocks)
        except OSError as e:
            _logger.debug('Could not record usage block for account %s: %s', account, type(e).__name__)


def _live_token(credentials):
    from claude_swap import oauth
    data = oauth.extract_oauth_data(credentials) if isinstance(credentials, str) else None
    token = data.get('accessToken') if data else None
    if not isinstance(token, str) or not token or oauth.is_oauth_token_expired(data.get('expiresAt')):
        return None
    return token


def _live_outcome(account, token):
    from claude_swap import oauth
    usage = read_live_usage(token)
    if usage is None:
        return None
    pct = lambda key: f"{usage[key]['pct']:g}%" if key in usage else 'n/a'
    _logger.info('Live usage for account %s (usage check blocked): 5h %s, 7d %s', account, pct('five_hour'), pct('seven_day'))
    return oauth.UsageOutcome(usage)


def wrap(original):
    """oauth.try_fetch_usage_for_account that reads live usage while the endpoint answers 429."""
    def try_fetch_usage_for_account(account_num, email, credentials, *args, **kwargs):
        from claude_swap import oauth, usage_store
        account = str(account_num)
        token = _live_token(credentials)  # None when missing or expired: then the original owns refreshing
        if token and time.time() < read_blocks().get(account, 0.0):
            return _live_outcome(account, token) or oauth.UsageOutcome(None, error='http-429')
        outcome = original(account_num, email, credentials, *args, **kwargs)
        if outcome.error != 'http-429':
            _set_block(account, None)
            return outcome
        _set_block(account, time.time() + (outcome.retry_after_s or 0) + usage_store.RETRY_AFTER_MARGIN_S)
        return (_live_outcome(account, token) if token else None) or outcome

    try_fetch_usage_for_account.original = original
    try_fetch_usage_for_account.live_usage_wrapper = True
    return try_fetch_usage_for_account


def install():
    """Patch Claude Swap in this process. Safe to call repeatedly: never stacks wrappers."""
    from claude_swap import oauth
    if getattr(oauth.try_fetch_usage_for_account, 'live_usage_wrapper', None) is not True:
        oauth.try_fetch_usage_for_account = wrap(oauth.try_fetch_usage_for_account)
