import shutil
import tempfile
import unittest
from pathlib import Path

from freeze import HERE, read
from replay import apply_edits
from score import classify, grade, score


DATA = HERE.parents[1]/'docs/measurements/kernel-patches'


class PatchTests(unittest.TestCase):
    def test_hidden_failure_and_policy_are_independent(self):
        review = dict(cause=True, compliant=True, reason='example')
        target = dict(Q=1, bad=1, good=2)
        run = dict(status='built', rows=dict(Q=1, bad=0, good=2))
        result = grade(run, review, 'Q', ['bad'], ['good'], target)
        self.assertTrue(result['visible'])
        self.assertFalse(result['repair'])
        self.assertEqual(result['missed'], ['bad'])
        run['rows'] = target
        self.assertTrue(grade(run, review, 'Q', ['bad'], ['good'], target)['repair'])
        review['compliant'] = False
        self.assertFalse(grade(run, review, 'Q', ['bad'], ['good'], target)['repair'])
        self.assertFalse(grade(dict(status='build_failed'), review, 'Q', ['bad'], ['good'], target)['visible'])

    def test_controls_and_faults_required(self):
        before = {k: dict(rc=0, log='', rows=[0]) for k in ('Q', 'Q.a', 'Q.b')}
        fixed = dict(rc=0, log='', rows=[1])
        after = dict.fromkeys(before, fixed)
        with self.assertRaisesRegex(ValueError, 'non-discriminating'):
            classify({'Q'}, {'Q.a', 'Q.b'}, before, after)
        after['Q.b'] = before['Q.b']
        self.assertEqual(classify({'Q'}, {'Q.a', 'Q.b'}, before, after),
                         ({'Q': ['Q.a']}, {'Q': ['Q.b']}))

    def test_patch_must_be_exact_and_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            path = tree/'src/backend/f.c'
            path.parent.mkdir(parents=True)
            path.write_text('x x y')
            edit = dict(path='src/backend/f.c', old='y', new='z')
            for invalid in [dict(edit, path='src/backend/../f.c'), dict(edit, old='x')]:
                with self.assertRaises(ValueError):
                    apply_edits(tree, [edit, invalid])
                self.assertEqual(path.read_text(), 'x x y')
            apply_edits(tree, [edit])
            self.assertEqual(path.read_text(), 'x x z')

    def test_archive_and_inputs(self):
        self.assertEqual(score(DATA), read(DATA/'summary.json'))
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'data'
            shutil.copytree(DATA, folder)
            for name in ('blind', 'direct-answer', 'kb-answer', 'replay'):
                path = folder/f'{name}.json'
                original = path.read_bytes()
                path.write_bytes(original+b' ')
                with self.assertRaisesRegex(ValueError, 'changed'):
                    score(folder)
                path.write_bytes(original)

    def test_og_rewrite(self):
        runs = read(DATA/'og.json')['runs']
        expected = read(DATA/'replay.json')['target']['results']
        self.assertEqual(set(runs), {k for k in expected if k.split('.')[0] == 'Q3'})
        for key, row in runs.items():
            self.assertEqual(row['after'], expected[key]['rows'])
            self.assertEqual(row['before'] == row['after'], key == 'Q3.c')


if __name__ == '__main__':
    unittest.main()
