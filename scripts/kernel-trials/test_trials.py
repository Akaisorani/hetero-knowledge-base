import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from evidence import Evidence, terms
from score import score


FIRST = Path(__file__).resolve().parents[2]/'docs/measurements/kernel-trials/first'


class Trials(unittest.TestCase):
    def test_freeze_and_replay_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'example'
            shutil.copytree(FIRST, root)
            self.assertEqual(score(root)['direct']['total'], 12)
            patchfile = root/'kb.json'
            original = patchfile.read_bytes()
            fixes = json.loads(original)
            fixes['A4'] = 'select 1;'
            patchfile.write_text(json.dumps(fixes))
            with self.assertRaisesRegex(ValueError, 'SQL differs'):
                score(root)
            patchfile.write_bytes(original)
            with (root/'blind.json').open('ab') as f:
                f.write(b' ')
            with self.assertRaisesRegex(ValueError, 'changed artifact'):
                score(root)

    def test_followup_records_match_rubric(self):
        folder = FIRST.parent/'second'
        rubric = Path(__file__).with_name('followup-rubric.json')
        keys = set(json.loads(rubric.read_bytes()))
        self.assertEqual(set(json.loads((folder/'blind.json').read_bytes())), keys)
        self.assertEqual(set(json.loads((folder/'context.json').read_bytes())['results']), keys)
        for result in score(folder).values():
            self.assertEqual((result['total'], result['both']), (5, 5))
            self.assertEqual((result['controls'], result['abstained']), (2, 2))

    def test_original_and_variant_both_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/'example'
            shutil.copytree(FIRST, root)
            path = root/'direct-1.json'
            rows = json.loads(path.read_bytes())
            rows['A1']['ok'] = False
            path.write_text(json.dumps(rows))
            self.assertEqual(score(root)['direct']['repair'], 11)
            del rows['B2']
            path.write_text(json.dumps(rows))
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                score(root)

    def test_adjacent_registries_are_not_mixed(self):
        agent = Evidence.__new__(Evidence)
        agent.index = {'objects': [1]}
        hit = dict(relative='a.c', source=dict(start_line=1, end_line=8, version=1), object_id='id')
        source = ['struct item other_ops[N] = {', '{"unrelated", OPT_A}', '};',
                  'struct item local_ops[N] = {', '{"first", OPT_B}', '{"second", OPT_C}',
                  '{"third", OPT_D}', '};']
        row = dict(log='', stack=[], config={'local_ops': 'first'}, metrics={})
        with patch.object(agent, 'search', return_value=[hit]), patch.object(agent, 'original', return_value=source):
            self.assertEqual(agent.incident(row, brief=True),
                             ['a.c:5-7 local_ops candidates: first, second, third'])

    def test_service_contract_does_not_become_query(self):
        row = dict(log='ERROR: serialization failure', stack=['ExecUpdate'],
                   metrics={'lock': 'AccessExclusiveLock'}, config={'service_contract': 'secret_token'})
        q = list(terms(row, brief=True))
        self.assertIn('ExecUpdate', q)
        self.assertIn('AccessExclusiveLock', q)
        self.assertNotIn('secret_token', str(q))


if __name__ == '__main__':
    unittest.main()
