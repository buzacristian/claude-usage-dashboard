"""Hourly token activity per pool account, read from local Claude Code transcripts.

Pool CLI sessions write `session-owner` records naming the signed-in organization.
Sessions without one (Claude Desktop, CLI use before the pool) stay unattributed.
Only token counts, model names and timestamps leave this module; never transcript text.
"""
import datetime as dt
import json
import os
import sys
import threading
import time
from pathlib import Path

PROJECTS = Path.home() / '.claude' / 'projects'
if sys.platform == 'win32' and os.environ.get('CLAUDE_CONFIG_DIR'):
    PROJECTS = Path(os.environ['CLAUDE_CONFIG_DIR']) / 'projects'  # Windows: the laptop's config folder
DAYS = 31
LOCK = threading.Lock()
FILES = {}     # path -> {'offset', 'size', 'owner', 'session', 'keys', 'buckets'}
SEEN = {}      # (message id, request id) -> path that counted it
SESSION_OWNERS = {}


def _hour(stamp):
    try:
        moment = dt.datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    except (AttributeError, ValueError):
        return None
    return int(moment.timestamp()) // 3600 * 3600


def _forget(path):
    entry = FILES.pop(path, None)
    for key in (entry or {}).get('keys', ()):
        if SEEN.get(key) == path:
            del SEEN[key]


def _read(path, size):
    entry = FILES.get(path)
    if entry is None or size < entry['size']:
        # A rewritten file is parsed again from the start.
        _forget(path)
        entry = FILES[path] = {'offset': 0, 'size': 0, 'owner': None, 'session': None, 'keys': set(), 'buckets': {}}
    with path.open('rb') as stream:
        stream.seek(entry['offset'])
        for raw in stream:
            if not raw.endswith(b'\n'):
                break  # Partial line still being written; read it next time.
            entry['offset'] += len(raw)
            if b'"session-owner"' not in raw and b'"usage"' not in raw:
                continue
            try:
                row = json.loads(raw)
            except ValueError:
                continue
            if row.get('type') == 'session-owner':
                entry['owner'] = row.get('organizationUuid')
                if row.get('sessionId') and entry['owner']:
                    SESSION_OWNERS[row['sessionId']] = entry['owner']
                continue
            message = row.get('message') or {}
            usage = message.get('usage')
            if row.get('type') != 'assistant' or not isinstance(usage, dict):
                continue
            key = (message.get('id'), row.get('requestId'))
            if key in SEEN:
                continue
            hour = _hour(row.get('timestamp'))
            if hour is None:
                continue
            SEEN[key] = path
            entry['keys'].add(key)
            entry['session'] = entry['session'] or row.get('sessionId')
            # Owner None means "resolve from the session" (subagent files carry no owner line).
            bucket = (hour, entry['owner'], message.get('model') or 'unknown')
            totals = entry['buckets'].setdefault(bucket, [0, 0, 0, 0])
            totals[0] += usage.get('input_tokens') or 0
            totals[1] += usage.get('output_tokens') or 0
            totals[2] += usage.get('cache_creation_input_tokens') or 0
            totals[3] += usage.get('cache_read_input_tokens') or 0
    entry['size'] = size


def scan():
    """Return {'buckets': [[hour, organizationUuid|None, model, input, output, cacheWrite, cacheRead]]}."""
    cutoff = time.time() - DAYS * 86400
    with LOCK:
        present = set()
        for path in PROJECTS.glob('**/*.jsonl'):
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_mtime < cutoff:
                continue
            present.add(path)
            if path not in FILES or stat.st_size != FILES[path]['size']:
                try:
                    _read(path, stat.st_size)
                except OSError:
                    continue
        for path in set(FILES) - present:
            _forget(path)
        merged = {}
        for entry in FILES.values():
            for (hour, owner, model), values in entry['buckets'].items():
                if hour < cutoff:
                    continue
                owner = owner or SESSION_OWNERS.get(entry['session'])
                totals = merged.setdefault((hour, owner, model), [0, 0, 0, 0])
                for i, value in enumerate(values):
                    totals[i] += value
    rows = [[hour, owner, model, *values] for (hour, owner, model), values in merged.items()]
    rows.sort(key=lambda row: (row[0], row[1] or '', row[2]))
    return {'scannedAt': dt.datetime.now(dt.timezone.utc).isoformat(), 'days': DAYS, 'buckets': rows}


if __name__ == '__main__':
    started = time.time()
    result = scan()
    print(len(result['buckets']), 'buckets in', round(time.time() - started, 1), 's')
    started = time.time()
    scan()
    print('rescan', round(time.time() - started, 2), 's')
