"""Small negative controls for isolation, scoring and the log locator."""
import io
from hashlib import sha256
from pathlib import Path
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import kernel_corpus
import kernel_grade
import kernel_locate


class FullTree(unittest.TestCase):
    def test_unknown_fields_fail_before_search(self):
        with self.assertRaises(ValueError):
            kernel_locate.query({'log': 'duplicate key', 'answer': 'wrong.c'})
        self.assertEqual(kernel_locate.query({'metrics': 'lag=20'}), '')
        self.assertEqual(kernel_locate.query({'stack': ['WorkerMain', 'FlushPage']}), 'workermain flushpage')

    def test_grade_distinguishes_file_line_and_abstention(self):
        truth = {'a': ['dir/a.c', 20], 'b': None}
        files = {'dir/a.c', 'other/a.c'}
        rows = {'a': [['other/a.c', 20, 20], ['dir/a.c', 26, 26]], 'b': []}
        grade = kernel_grade.grade(rows, truth, files)
        self.assertEqual([grade[k] for k in ('top1', 'top5', 'near', 'abstained')], [0, 1, 0, 1])
        rows['a'][1][1:] = [25, 25]
        self.assertEqual(kernel_grade.grade(rows, truth, files)['near'], 1)
        rows['a'].append(rows['a'][0])
        with self.assertRaises(ValueError):
            kernel_grade.grade(rows, truth, files)

    def test_only_archive_code_is_ingested(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root/'src.tar'
            (root/'answer.c').write_text('secret', encoding='ascii')
            with tarfile.open(archive, 'w') as tar:
                for name in ('source/one.c', 'source/dir/two.cpp', 'source/dir/three.h',
                             'source/release.md', 'source/tests/expected.out'):
                    item = tarfile.TarInfo(name)
                    item.size = 2
                    tar.addfile(item, io.BytesIO(b'ab'))
            with self.assertRaises(ValueError):
                kernel_corpus.build(None, archive, root/'bad', 'wrong')
            with patch('kernel_corpus.subprocess.check_output',
                       return_value=b'{"objects":3,"scan":{"indexed":3,"failed_paths":0}}'):
                kernel_corpus.build('kb', archive, root/'good', sha256(archive.read_bytes()).hexdigest())
            self.assertEqual({f.name for f in (root/'good'/'0'/'src').rglob('*') if f.is_file()},
                             {'one.c', 'two.cpp', 'three.h'})

    def test_repeated_words_break_ties(self):
        query = 'canceling statement due statement timeout'.split()
        score = kernel_locate.score
        self.assertGreater(score('canceling statement due to statement timeout', query),
                           score('canceling statement due to lock timeout', query))


if __name__ == '__main__':
    unittest.main()
