import json
import os
from pathlib import Path
import sys
import time
import urllib.request
kind = sys.argv[1]
try:
    if kind == 'web':
        req = urllib.request.Request('http://127.0.0.1:8080/health', headers={'Host':'127.0.0.1:8080'})
        with urllib.request.urlopen(req,timeout=5) as response:
            healthy = json.load(response).get('status') == 'ok'
    else:
        value = json.loads((Path(os.environ.get('CLAUDE_POOL_DATA_DIR','/data')) / (kind+'-heartbeat.json')).read_text())
        healthy = value.get('state') == 'ok' and 0 <= time.time()-value['time'] < 240
except Exception:
    healthy = False
sys.exit(0 if healthy else 1)
