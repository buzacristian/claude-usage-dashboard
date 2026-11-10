import datetime as dt
import tempfile
import unittest
from pathlib import Path

import usage_calls


def stamp(hour, minute=0):
    return f'2026-11-04T{hour:02}:{minute:02}:00.000Z'


def utc(hour, minute=0):
    return dt.datetime(2026, 11, 4, hour, minute, tzinfo=dt.timezone.utc).timestamp()


def local(hour, minute=0):
    return dt.datetime.fromtimestamp(utc(hour, minute)).strftime('%Y-%m-%d %H:%M:%S') + ',000'


class UsageCallsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write_session(self, name, *lines):
        (self.folder / f'{name}.log').write_text(''.join(line + '\n' for line in lines))

    def test_classifies_each_line_and_read_kind(self):
        self.write_session('a',
            f'{stamp(10)} [DEBUG] fetchUtilization: GET /api/oauth/usage (attempt 1)',
            f'{stamp(10, 1)} [DEBUG] fetchUtilization: 200 after 1 attempt(s)',
            f'{stamp(10, 2)} [DEBUG] fetchUtilization: GET /api/oauth/usage?at_wall=1&skip_spend=1 (attempt 1)',
            f'{stamp(10, 3)} [DEBUG] fetchUtilization: 429 remembered for this bearer; not asking again for 3600s',
            f'{stamp(10, 4)} [DEBUG] fetchUtilization: /api/oauth/usage replayed — blocked',
            f'{stamp(10, 5)} [DEBUG] something else entirely',
            'not a log line')
        calls = usage_calls.read_calls(self.folder)
        self.assertEqual([call['kind'] for call in calls], ['asked', 'ok', 'asked', 'refused', 'replayed'])
        self.assertEqual([call['read'] for call in calls], ['plain', None, 'at_wall', None, None])
        self.assertEqual(calls[0]['session'], 'a')

    def test_reads_swap_blocks_and_switches_in_local_time(self):
        path = self.folder / 'swap.log'
        path.write_text(f'{local(10)} - INFO - Switched from account 3 to 1\n'
                        f'{local(11)} - WARNING - Usage fetch failed for account 1: http-429, retry-after 3600s (budget)\n'
                        f'{local(12)} - INFO - Wrote target credentials\n')
        blocks, switches = usage_calls.read_swap(path)
        self.assertEqual(switches, [(utc(10), 1)])
        self.assertEqual(blocks, [(utc(11), 1)])

    def test_missing_swap_log_is_empty(self):
        self.assertEqual(usage_calls.read_swap(self.folder / 'none.log'), ([], []))

    def test_counts_only_calls_on_the_blocked_account_within_the_hour(self):
        switches = [(utc(8), 3), (utc(10), 1)]
        def asked(at):
            return {'at': at, 'session': 's', 'kind': 'asked', 'read': 'plain'}
        calls = [asked(utc(9, 50)),    # Other account was active.
                 asked(utc(10, 5)),    # Over an hour before the block.
                 asked(utc(10, 30)),
                 {'at': utc(10, 31), 'session': 's', 'kind': 'ok', 'read': None},
                 asked(utc(11, 5)),
                 asked(utc(11, 20))]   # After the block.
        self.assertEqual(len(usage_calls.asked_before(calls, switches, (utc(11, 10), 1))), 2)

    def test_report_lists_hours_and_blocks(self):
        calls = [{'at': utc(11, 5), 'session': 's1', 'kind': 'asked', 'read': 'at_wall'},
                 {'at': utc(11, 6), 'session': 's1', 'kind': 'refused', 'read': None}]
        text = usage_calls.report(calls, [(utc(11, 10), 1)], [(utc(10), 1)], utc(0))
        self.assertIn('2026-11-04 11:00', text)
        self.assertIn('at_wall 1', text)
        self.assertIn('2026-11-04 11:10:00 account #1: 1', text)
        self.assertNotIn('10:00  ', text)


if __name__ == '__main__':
    unittest.main()
