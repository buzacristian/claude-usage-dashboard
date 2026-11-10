"""Which pool sessions asked /api/oauth/usage, set beside Claude Swap's own 429s and account switches.

`claude-pool` gives every session a log holding only its usage-call lines. A call counts against
the account that was active at that moment, taken from Claude Swap's switch history.
Run: python3 usage_calls.py [hours]   (default 48)
"""
import collections
import datetime as dt
import re
import sys
import time
from pathlib import Path

CALLS = Path.home() / '.claude-cli-pool' / 'usage-calls'
SWAP_LOG = Path.home() / '.claude-swap-backup' / 'claude-swap.log'
CALL = re.compile(r'^(\S+Z) \[\w+\] fetchUtilization: (.*)$')
SWAP = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ - \w+ - '
                  r'(?:Usage fetch failed for account (\d+): http-429|Switched from account \d+ to (\d+))')
READS = ('at_wall', 'cedar_ember', 'starry_waterfall')
WINDOW = 3600


def read_calls(folder=CALLS):
    """Return [{'at', 'session', 'kind', 'read'}], kind being asked, ok, refused or replayed."""
    calls = []
    for path in sorted(folder.glob('*.log')):
        for line in path.read_text(errors='replace').splitlines():
            match = CALL.match(line)
            if not match:
                continue
            text = match[2]
            if text.startswith('GET '):
                kind = 'asked'
            elif text.startswith('200 after'):
                kind = 'ok'
            elif re.match(r'(429|403) remembered', text):
                kind = 'refused'
            elif ' replayed' in text:
                kind = 'replayed'
            else:
                continue
            read = next((name for name in READS if name in text), 'plain') if kind == 'asked' else None
            at = dt.datetime.fromisoformat(match[1].replace('Z', '+00:00')).timestamp()
            calls.append({'at': at, 'session': path.stem, 'kind': kind, 'read': read})
    return sorted(calls, key=lambda call: call['at'])


def read_swap(path=SWAP_LOG):
    """Return (429s, switches) from Claude Swap's log: [(time, account number)]. Its log is in local time."""
    blocks, switches = [], []
    if not path.exists():
        return blocks, switches
    for line in path.read_text(errors='replace').splitlines():
        match = SWAP.match(line)
        if not match:
            continue
        at = dt.datetime.strptime(match[1], '%Y-%m-%d %H:%M:%S').astimezone().timestamp()
        if match[2]:
            blocks.append((at, int(match[2])))
        else:
            switches.append((at, int(match[3])))
    return blocks, switches


def active_at(switches, at):
    current = None
    for moment, account in switches:
        if moment > at:
            break
        current = account
    return current


def asked_before(calls, switches, block):
    """Session calls that reached the blocked account in the hour before a Claude Swap 429."""
    at, account = block
    return [call for call in calls if call['kind'] == 'asked' and at - WINDOW <= call['at'] <= at
            and active_at(switches, call['at']) == account]


def report(calls, blocks, switches, since):
    hours = collections.defaultdict(lambda: {'sessions': set(), 'reads': collections.Counter(), 'kinds': collections.Counter(), 'swap': 0})
    for call in calls:
        if call['at'] >= since:
            row = hours[int(call['at']) // 3600 * 3600]
            row['sessions'].add(call['session'])
            row['kinds'][call['kind']] += 1
            if call['read']:
                row['reads'][call['read']] += 1
    for at, _ in blocks:
        if at >= since:
            hours[int(at) // 3600 * 3600]['swap'] += 1
    lines = [f"{'Hour (UTC)':<17}{'Active':<8}{'Sessions':<10}{'Asked':<7}{'OK':<5}{'Refused':<9}{'Replayed':<10}{'Swap 429':<10}Reads"]
    for hour in sorted(hours):
        row = hours[hour]
        stamp = dt.datetime.fromtimestamp(hour, dt.timezone.utc).strftime('%Y-%m-%d %H:%M')
        active = active_at(switches, hour + 3599)
        reads = ', '.join(f'{name} {count}' for name, count in row['reads'].most_common())
        kinds = row['kinds']
        lines.append(f"{stamp:<17}{'#' + str(active) if active else '?':<8}{len(row['sessions']):<10}{kinds['asked']:<7}"
                     f"{kinds['ok']:<5}{kinds['refused']:<9}{kinds['replayed']:<10}{row['swap']:<10}{reads}")
    recent = [block for block in blocks if block[0] >= since]
    if recent:
        lines += ['', 'Session calls reaching the account in the hour before each Claude Swap 429:']
        for block in recent:
            stamp = dt.datetime.fromtimestamp(block[0], dt.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            lines.append(f'  {stamp} account #{block[1]}: {len(asked_before(calls, switches, block))}')
    return '\n'.join(lines)


if __name__ == '__main__':
    window = float(sys.argv[1]) if len(sys.argv) > 1 else 48
    blocks, switches = read_swap()
    print(report(read_calls(), blocks, switches, time.time() - window * 3600))
