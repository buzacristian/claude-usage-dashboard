#!/usr/bin/env python3
"""Container-owned collection and rotation schedules; native calls use the bridge."""
import datetime as dt
import json
import os
from pathlib import Path
import signal
import sys
import threading
import time
from bridge_client import request

STOP = threading.Event()
for sig in (signal.SIGTERM, signal.SIGINT):
    signal.signal(sig, lambda *_: STOP.set())
DATA = Path(os.environ.get('CLAUDE_POOL_DATA_DIR', '/data'))


def heartbeat(kind, state='ok', error=None):
    payload = {'time': time.time(), 'state': state}
    if error:
        payload['error'] = error
    path = DATA / (kind + '-heartbeat.json')
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload))
    tmp.chmod(0o600)
    tmp.replace(path)


def run(kind):
    if kind not in ('collector', 'rotation'):
        raise ValueError('Unknown worker')
    failures = 0
    if kind == 'collector':
        import server
    while not STOP.is_set():
        try:
            request('health', timeout=8)
            if kind == 'collector':
                server.refresh()
                result = {'event': 'collection-complete', 'errors': server.STATE.get('errors', {})}
            else:
                result = request('rotation', timeout=150)
                log = DATA / 'rotation.jsonl'
                with log.open('a') as stream:
                    for event in result.get('events', []):
                        stream.write(json.dumps(event) + '\n')
                log.chmod(0o600)
            heartbeat(kind)
            print(json.dumps({'worker': kind, 'at': dt.datetime.now(dt.timezone.utc).isoformat(), **result}), flush=True)
            failures = 0
        except Exception as exc:
            failures += 1
            heartbeat(kind, 'retrying', str(exc))
            print(json.dumps({'worker': kind, 'event': 'retry', 'error': str(exc), 'failures': failures}), flush=True)
            if failures >= 3:
                raise SystemExit(1)  # Docker's restart policy retries with a clean process.
        STOP.wait(60 if not failures else 20)


if __name__ == '__main__':
    run(sys.argv[1])
