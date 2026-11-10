import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path

import activity


def line(**row):
    return json.dumps(row) + '\n'


def reply(message_id, model, output, stamp=None, session='s1'):
    stamp = stamp or dt.datetime.now(dt.timezone.utc).isoformat()
    return line(type='assistant', sessionId=session, requestId='r-' + message_id, timestamp=stamp,
                message={'id': message_id, 'model': model, 'content': [{'type': 'text', 'text': 'secret'}],
                         'usage': {'input_tokens': 1, 'output_tokens': output,
                                   'cache_creation_input_tokens': 2, 'cache_read_input_tokens': 3}})


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.saved = activity.PROJECTS
        activity.PROJECTS = Path(self.temp.name)
        activity.FILES.clear(); activity.SEEN.clear(); activity.SESSION_OWNERS.clear()

    def tearDown(self):
        activity.PROJECTS = self.saved
        self.temp.cleanup()

    def test_attributes_pool_sessions_and_keeps_others_unlinked(self):
        project = activity.PROJECTS / 'p'
        (project / 's1' / 'subagents').mkdir(parents=True)
        (project / 's1.jsonl').write_text(line(type='session-owner', organizationUuid='org-a', sessionId='s1')
                                          + reply('m1', 'claude-opus-5-5', 10) + reply('m1', 'claude-opus-5-5', 10))
        (project / 's1' / 'subagents' / 'agent.jsonl').write_text(reply('m2', 'claude-haiku-5-5', 4))
        (project / 'desktop.jsonl').write_text(reply('m3', 'claude-opus-5-5', 7, session='s2'))
        result = activity.scan()
        rows = {(row[1], row[2]): row[3:] for row in result['buckets']}
        self.assertEqual(rows[('org-a', 'claude-opus-5-5')], [1, 10, 2, 3])  # duplicate line counted once
        self.assertEqual(rows[('org-a', 'claude-haiku-5-5')], [1, 4, 2, 3])  # subagent inherits session owner
        self.assertEqual(rows[(None, 'claude-opus-5-5')], [1, 7, 2, 3])
        self.assertNotIn('secret', json.dumps(result))

    def test_reads_only_new_complete_lines(self):
        path = activity.PROJECTS / 'p.jsonl'
        path.write_text(reply('m1', 'claude-opus-5-5', 10) + '{"type":"assistant"')
        activity.scan()
        with path.open('a') as stream:
            stream.write(',"partial":true}\n' + reply('m2', 'claude-opus-5-5', 5))
        totals = sum(row[4] for row in activity.scan()['buckets'])
        self.assertEqual(totals, 15)


if __name__ == '__main__':
    unittest.main()
