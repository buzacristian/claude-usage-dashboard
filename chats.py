#!/usr/bin/env python3
"""Claude Desktop chat processes on this Mac: what runs, what keeps it alive, and a guarded stop.

Read-only except stop(), which sends SIGTERM to one re-verified chat process. Runs in the native
bridge; the Docker containers cannot see the host's processes or home folder.
"""
import datetime as dt
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import time

HOME = Path.home()
CHAT_CODE = HOME / 'Library/Application Support/Claude/claude-code'
SESSIONS = HOME / 'Library/Application Support/Claude/claude-code-sessions'
PID_RECORDS = HOME / '.claude/sessions'
LOG_DIR = HOME / 'Library/Logs/Claude'
RUNS = Path(os.environ.get('CLI_WORKERS_RUNS', '/Users/macbook/Projects/fluks/cli-workers/runs'))
CAP = 10                      # Claude Desktop stops idle chats once this many chat processes are live.
CRON_PROTECTS = 72 * 3600     # A recurring job counts as live for 72 h after its "confirmed" line.
MAX_LOG_FILES = 5             # main.log, main1.log … each rotates at about 10 MB.
LOCAL_ID = re.compile(r'local_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
RESUME = re.compile(r'(?:^| )--resume[= ](' + UUID + r')(?= |$)')
LOG_TIME = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ')
CRON = re.compile(r'\[CCD\] Session (' + LOCAL_ID.pattern + r') cron ([0-9A-Za-z_-]+) (confirmed|deleted) \(active: (\d+)\)')
EVICT = re.compile(r'\[CliGovernor\] (?:pressure evicting|at cap=\d+; evicting) (' + LOCAL_ID.pattern + r')')
_LOCK = threading.Lock()
_LOG_CACHE = {}       # (device, inode) -> {'offset': int, 'events': [...]}; survives rotation renames.
_META_CACHE = {}      # path -> (mtime_ns, size, fields)


def chat_binary(command):
    """The Desktop-managed Claude Code binary, never the app, its helpers or ~/.local/bin/claude."""
    prefix = str(CHAT_CODE) + '/'
    if not command.startswith(prefix):
        return False
    rest = command[len(prefix):]
    # <version>/<hash>/claude.app/Contents/MacOS/claude, followed by its arguments.
    return re.match(r'[0-9A-Za-z._-]+/[0-9a-f]+/claude\.app/Contents/MacOS/claude(?: |$)', rest) is not None \
        and ' --output-format stream-json' in command


def parse_etime(text):
    days, _, clock = text.rpartition('-')
    parts = [int(p) for p in clock.split(':')]
    while len(parts) < 3:
        parts.insert(0, 0)
    return (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def parse_ps(text, now=None):
    """Rows of `ps -axo pid=,ppid=,rss=,%cpu=,etime=,lstart=,command=` run with TZ=UTC."""
    now = time.time() if now is None else now
    rows = []
    for line in text.splitlines():
        fields = line.split(None, 10)
        if len(fields) < 11:
            continue
        try:
            pid, ppid, rss = int(fields[0]), int(fields[1]), int(fields[2])
            cpu, uptime = float(fields[3]), parse_etime(fields[4])
        except ValueError:
            continue
        rows.append({'pid': pid, 'ppid': ppid, 'rssBytes': rss * 1024, 'cpu': cpu, 'uptime': uptime,
                     'started': now - uptime, 'lstart': ' '.join(fields[5:10]), 'command': fields[10].rstrip()})
    return rows


def run_ps():
    env = {'PATH': '/bin:/usr/bin', 'TZ': 'UTC', 'LC_ALL': 'C'}
    return subprocess.run(['/bin/ps', '-axww', '-o', 'pid=,ppid=,rss=,%cpu=,etime=,lstart=,command='],
                          capture_output=True, text=True, timeout=10, env=env, check=True).stdout


def load_json(path):
    try:
        with open(path) as handle:
            value = json.load(handle)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def pid_record(row):
    """~/.claude/sessions/<pid>.json, trusted only when it was written by this same process."""
    record = load_json(PID_RECORDS / ('%d.json' % row['pid']))
    if not record or record.get('pid') != row['pid']:
        return None
    if ' '.join(str(record.get('procStart', '')).split()) != row['lstart']:
        return None   # a reused pid: the record belongs to an older process
    return record


def identify(row):
    """cliSessionId and local id of a chat process, from its own pid record or its command line."""
    match = RESUME.search(row['command'])
    record = pid_record(row) or {}
    cli = record.get('sessionId') or (match.group(1) if match else None)
    local = record.get('hostSessionId')
    return {'cliSessionId': cli if isinstance(cli, str) and re.fullmatch(UUID, cli) else None,
            'sessionId': local if isinstance(local, str) and LOCAL_ID.fullmatch(local) else None,
            'status': record.get('status'), 'resumeFlag': match.group(1) if match else None,
            'recordSessionId': record.get('sessionId'), 'recordHost': record.get('hostSessionId')}


def session_files():
    """Chat metadata by local id and by cliSessionId; each file is re-read only when it changes."""
    by_local, by_cli, seen = {}, {}, set()
    try:
        paths = list(SESSIONS.glob('*/*/local_*.json'))
    except OSError:
        paths = []
    for path in paths:
        key = str(path)
        seen.add(key)
        try:
            stat = path.stat()
        except OSError:
            continue
        cached = _META_CACHE.get(key)
        if not cached or cached[0] != stat.st_mtime_ns or cached[1] != stat.st_size:
            value = load_json(path) or {}
            fields = {k: value.get(k) for k in ('sessionId', 'cliSessionId', 'title', 'cwd', 'model',
                                                 'lastActivityAt', 'createdAt', 'isArchived')}
            cached = _META_CACHE[key] = (stat.st_mtime_ns, stat.st_size, fields)
        fields = cached[2]
        if isinstance(fields.get('sessionId'), str):
            by_local[fields['sessionId']] = fields
        if isinstance(fields.get('cliSessionId'), str):
            by_cli[fields['cliSessionId']] = fields
    for key in set(_META_CACHE) - seen:
        del _META_CACHE[key]
    return by_local, by_cli


def log_stamp(line):
    match = LOG_TIME.match(line)
    if not match:
        return None
    try:
        return time.mktime(time.strptime(match.group(1), '%Y-%m-%d %H:%M:%S'))
    except (ValueError, OverflowError):
        return None


def parse_log_lines(lines):
    """Cron and eviction events from app log lines, oldest first."""
    events = []
    for line in lines:
        if '[CCD] Session local_' in line and ' cron ' in line:
            match = CRON.search(line)
            if match and (stamp := log_stamp(line)) is not None:
                events.append({'t': stamp, 'kind': match.group(3), 'session': match.group(1), 'job': match.group(2)})
        elif '[CliGovernor]' in line and 'evicting local_' in line:
            match = EVICT.search(line)
            if match and (stamp := log_stamp(line)) is not None:
                events.append({'t': stamp, 'kind': 'evicted', 'session': match.group(1)})
    return events


def read_new(path, entry):
    """Parse only the bytes appended since the last read; whole lines only."""
    with open(path, 'rb') as handle:
        handle.seek(entry['offset'])
        chunk = handle.read()
    end = chunk.rfind(b'\n') + 1
    if end:
        entry['events'].extend(parse_log_lines(chunk[:end].decode('utf-8', 'replace').splitlines()))
        entry['offset'] += end


def log_events(since):
    """Events from main.log and its rotations back to `since`. Rotated files are parsed once (cached by
    inode, so a rename keeps its cache); the live file is read incrementally."""
    files = []
    for index in range(MAX_LOG_FILES):
        path = LOG_DIR / ('main.log' if index == 0 else 'main%d.log' % index)
        try:
            stat = path.stat()
        except OSError:
            break
        files.append((path, stat))
        if stat.st_mtime < since:
            break   # older rotations end even earlier
    keep, events = set(), []
    for path, stat in reversed(files):
        key = (stat.st_dev, stat.st_ino)
        keep.add(key)
        entry = _LOG_CACHE.get(key)
        if entry is None or stat.st_size < entry['offset']:
            entry = _LOG_CACHE[key] = {'offset': 0, 'events': []}
        if stat.st_size > entry['offset']:
            try:
                read_new(path, entry)
            except OSError:
                continue
        events.extend(entry['events'])
    for key in set(_LOG_CACHE) - keep:
        del _LOG_CACHE[key]
    return [event for event in events if event['t'] >= since]


def cron_jobs(events, session, started, now):
    """Jobs this process still holds: confirmed after it started and not deleted since. Cron jobs die
    with the process, so earlier lines belong to an older process of the same chat."""
    jobs = {}
    for event in events:
        if event['session'] != session or event['kind'] not in ('confirmed', 'deleted') or event['t'] < started - 1:
            continue
        if event['kind'] == 'confirmed':
            jobs[event['job']] = event['t']
        else:
            jobs.pop(event['job'], None)
    return [{'id': job, 'confirmedAt': iso(at), 'protectsUntil': iso(at + CRON_PROTECTS),
             'protects': now - at < CRON_PROTECTS} for job, at in sorted(jobs.items(), key=lambda item: item[1])]


def evictions(events, session, today):
    times = [event['t'] for event in events if event['kind'] == 'evicted' and event['session'] == session]
    return {'today': sum(1 for t in times if t >= today), 'last': iso(max(times)) if times else None}


def pid_alive(value):
    try:
        pid = int(value)
        if pid <= 1:
            return False
        os.kill(pid, 0)   # existence check only; signal 0 delivers nothing
        return True
    except (TypeError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def workers_by_owner():
    """Live CLI workers (cli-workers runs) grouped by the chat that owns them."""
    owners = {}
    try:
        dirs = [path for path in RUNS.glob('*/*') if (path / 'meta.json').is_file()]
    except OSError:
        return owners
    for path in dirs:
        if (path / 'exit.json').exists():
            continue
        meta = load_json(path / 'meta.json') or {}
        owner = meta.get('owner')
        if not isinstance(owner, str):
            continue
        supervisor = meta.get('supervisor_pid')
        if not (pid_alive(supervisor) if supervisor else pid_alive(meta.get('pid'))):
            continue
        state = load_json(path / 'state.json') or {}
        owners.setdefault(owner, []).append({
            'name': str(meta.get('name') or path.name), 'run': path.parent.name,
            'busy': bool(state.get('in_turn')), 'direct': not meta.get('parent'),
        })
    return owners


def iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat().replace('+00:00', 'Z') if epoch is not None else None


def ms_iso(value):
    return iso(value / 1000) if isinstance(value, (int, float)) and value > 0 else None


def tree_rss(rows):
    children = {}
    for row in rows:
        children.setdefault(row['ppid'], []).append(row)
    def total(row, depth=0):
        if depth > 50:
            return 0
        return row['rssBytes'] + sum(total(child, depth + 1) for child in children.get(row['pid'], []))
    return total


def snapshot(ps_text=None, now=None):
    """Every live Desktop chat process with what protects it; read-only."""
    now = time.time() if now is None else now
    with _LOCK:
        rows = parse_ps(ps_text if ps_text is not None else run_ps(), now)
        chats = [row for row in rows if chat_binary(row['command'])]
        by_local, by_cli = session_files()
        oldest = min([row['started'] for row in chats] + [now - CRON_PROTECTS])
        errors = []
        try:
            events = log_events(oldest - 60)
        except OSError:
            events, errors = [], ['The Claude app log could not be read; cron jobs and evictions are unknown.']
        owners = workers_by_owner()
    midnight = time.mktime(dt.datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timetuple())
    subtree, result = tree_rss(rows), []
    for row in chats:
        ident = identify(row)
        meta = by_local.get(ident['sessionId']) or by_cli.get(ident['cliSessionId']) or {}
        local = ident['sessionId'] or meta.get('sessionId')
        cli = ident['cliSessionId'] or meta.get('cliSessionId')
        crons = cron_jobs(events, local, row['started'], now) if local else []
        mine = owners.get(cli, []) if cli else []
        live_crons = [job for job in crons if job['protects']]
        reasons = ['Scheduled job %s (confirmed %s)' % (job['id'], job['confirmedAt']) for job in live_crons]
        if mine:
            reasons.append('%d CLI worker%s running: %s' % (len(mine), '' if len(mine) == 1 else 's',
                                                            ', '.join(w['name'] for w in mine)))
        result.append({
            'pid': row['pid'], 'sessionId': local, 'cliSessionId': cli,
            'title': meta.get('title') or ('Starting chat' if not local else 'Untitled chat'),
            'cwd': meta.get('cwd'), 'model': meta.get('model'), 'archived': bool(meta.get('isArchived')),
            'status': ident['status'], 'rssBytes': row['rssBytes'], 'treeRssBytes': subtree(row),
            'cpu': row['cpu'], 'uptimeSeconds': row['uptime'], 'startedAt': iso(row['started']),
            'lastActivityAt': ms_iso(meta.get('lastActivityAt')), 'createdAt': ms_iso(meta.get('createdAt')),
            'crons': crons, 'keptAlive': bool(live_crons), 'hasWorkers': bool(mine), 'reasons': reasons,
            'workers': {'count': len(mine), 'busy': sum(1 for w in mine if w['busy']),
                        'names': [w['name'] for w in mine]},
            'evictions': evictions(events, local, midnight) if local else {'today': 0, 'last': None},
            'stoppable': bool(local and cli),
        })
    result.sort(key=lambda chat: (not chat['keptAlive'], -chat['rssBytes']))
    return {
        'scannedAt': iso(now), 'cap': CAP, 'errors': errors, 'chats': result,
        'totals': {'chats': len(result), 'cap': CAP,
                   'rssBytes': sum(chat['rssBytes'] for chat in result),
                   'treeRssBytes': sum(chat['treeRssBytes'] for chat in result),
                   'keptAlive': sum(1 for chat in result if chat['keptAlive']),
                   'evictionsToday': sum(1 for event in events if event['kind'] == 'evicted' and event['t'] >= midnight)},
    }


def stop(body, ps_text=None, kill=os.kill):
    """SIGTERM the one live process of chat body['sessionId'], re-resolved from ps right now.

    The target must run the Desktop chat binary and carry the chat's cliSessionId: on its command line
    (--resume=<id>), or in the pid record Claude Code wrote for that very process (pid and start time
    match). Any pid the caller sends is ignored."""
    session = body.get('sessionId') if isinstance(body, dict) else None
    if not isinstance(session, str) or not LOCAL_ID.fullmatch(session):
        raise ValueError('Send the chat as {"sessionId": "local_…"}.')
    with _LOCK:
        by_local, _ = session_files()
        meta = by_local.get(session)
        cli = (meta or {}).get('cliSessionId')
        if not meta:
            raise ValueError('No Claude Desktop chat %s exists on this Mac.' % session)
        if not isinstance(cli, str) or not re.fullmatch(UUID, cli):
            raise ValueError('Chat %s has no Claude Code session yet, so it cannot be matched to a process.' % session)
        rows = parse_ps(ps_text if ps_text is not None else run_ps())
        targets = []
        for row in rows:
            if not chat_binary(row['command']):
                continue
            ident = identify(row)
            record_cli, record_host = ident['recordSessionId'], ident['recordHost']
            if record_cli is not None or record_host is not None:
                # The process's own record decides; it must name this chat and nothing else.
                if record_cli == cli and record_host in (None, session) and ident['resumeFlag'] in (None, cli):
                    targets.append(row)
            elif ident['resumeFlag'] == cli:
                targets.append(row)
        if not targets:
            raise ValueError('Chat "%s" has no running process; nothing was stopped.' % (meta.get('title') or session))
        if len(targets) > 1:
            raise ValueError('Chat "%s" matches %d processes; refusing to guess. Nothing was stopped.'
                             % (meta.get('title') or session, len(targets)))
        target = targets[0]
        if target['pid'] in (os.getpid(), os.getppid()) or target['pid'] <= 1:
            raise ValueError('Refusing to stop this process.')
        kill(target['pid'], signal.SIGTERM)
    return {'stopped': {'pid': target['pid'], 'sessionId': session, 'cliSessionId': cli,
                        'title': meta.get('title')},
            'message': 'Stopped "%s" (process %d). Reopen it in Claude Desktop to start it again.'
                       % (meta.get('title') or session, target['pid'])}


if __name__ == '__main__':
    print(json.dumps(snapshot(), indent=2))
