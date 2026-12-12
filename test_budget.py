"""Tests for budget: update patterns from hand-made operation lists."""
import unittest

import budget
from powercut import Op

INODES = {"conf": 0}


def patterns(ops):
    return {use.path: use.pattern for use in budget.classify(ops, INODES)}


class BudgetTest(unittest.TestCase):
    def test_rename_without_sync(self):
        ops = [Op("creat", "tmp", ino=1), Op("write", "tmp", ino=1, data=b"new"),
               Op("rename", "tmp", dest="conf", ino=1, replaces=True)]
        self.assertEqual(patterns(ops), {"conf": "rename, no sync"})

    def test_atomic_save(self):
        ops = [Op("creat", "tmp", ino=1), Op("write", "tmp", ino=1, data=b"new"),
               Op("fsync", "tmp", ino=1),
               Op("rename", "tmp", dest="conf", ino=1, replaces=True)]
        self.assertEqual(patterns(ops), {"conf": "atomic save"})

    def test_truncate_with_and_without_sync(self):
        ops = [Op("truncate", "conf", ino=0, size=0),
               Op("write", "conf", ino=0, data=b"new")]
        self.assertEqual(patterns(ops), {"conf": "truncate, no sync"})
        ops.append(Op("fsync", "conf", ino=0))
        self.assertEqual(patterns(ops), {"conf": "truncate, synced"})

    def test_new_file_and_in_place(self):
        ops = [Op("creat", "key", ino=1), Op("write", "key", ino=1, data=b"k"),
               Op("write", "conf", ino=0, data=b"x"), Op("fsync", "conf", ino=0)]
        self.assertEqual(patterns(ops), {"key": "new file, no sync",
                                         "conf": "in place, synced"})

    def test_every_pattern_has_a_row(self):
        for pattern in budget.LOSS:
            self.assertEqual(len(budget.LOSS[pattern]), len(budget.FILESYSTEMS))


if __name__ == "__main__":
    unittest.main()
