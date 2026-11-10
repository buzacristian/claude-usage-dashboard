"""Authenticated, fixed-purpose RPC to the native macOS credential bridge."""
import json
import os
from pathlib import Path
import urllib.error
import urllib.request


def request(operation, body=None, timeout=100):
    allowed = {'health', 'management', 'accounts', 'cost', 'activity', 'action', 'rotation', 'chats', 'chats/stop'}
    if operation not in allowed:
        raise ValueError('Unsupported native bridge operation')
    token = Path(os.environ['CLAUDE_POOL_BRIDGE_TOKEN_FILE']).read_text().strip()
    base = os.environ['CLAUDE_POOL_BRIDGE_URL'].rstrip('/')
    req = urllib.request.Request(base + '/' + operation,
        data=json.dumps(body or {}).encode() if operation not in ('health', 'management', 'chats') else None,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            message = json.load(exc).get('error', 'Native bridge request failed')
        except (ValueError, AttributeError):
            message = 'Native bridge request failed'
        raise ValueError(message) from None
    except (urllib.error.URLError, TimeoutError):
        raise ValueError('The macOS credential bridge is unavailable; retrying automatically.') from None
