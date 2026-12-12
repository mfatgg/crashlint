"""Tests for powercut: crash-state models on hand-made operation lists."""
import unittest

import powercut
from powercut import Op

OLD = {"conf": b"old"}
INODES = {"conf": 0}


def states(ops, model, bound=2):
    """All distinct contents of 'conf' (None = missing) over all crash points."""
    seen = set()
    for end in range(-1, len(ops)):
        for dropped in powercut.drop_sets(ops, end, model, bound):
            files, _dirs, _modes = powercut.apply_ops(ops, end, dropped, OLD, INODES, [])
            seen.add(files.get("conf"))
    return seen


class PowercutTest(unittest.TestCase):
    def test_truncate_rewrite_can_leave_an_empty_file(self):
        ops = [Op("truncate", "conf", ino=0, size=0),
               Op("write", "conf", ino=0, data=b"new")]
        for model in powercut.MODELS:
            self.assertIn(b"", states(ops, model))

    def test_atomic_replace_is_old_or_new_in_both_models(self):
        ops = [Op("creat", "tmp", ino=1), Op("write", "tmp", ino=1, data=b"new"),
               Op("fsync", "tmp", ino=1),
               Op("rename", "tmp", dest="conf", ino=1, replaces=True),
               Op("fsyncdir", ".")]
        for model in powercut.MODELS:
            self.assertEqual(states(ops, model), {b"old", b"new"})

    def test_rename_without_fsync_depends_on_the_model(self):
        ops = [Op("creat", "tmp", ino=1), Op("write", "tmp", ino=1, data=b"new"),
               Op("rename", "tmp", dest="conf", ino=1, replaces=True)]
        self.assertEqual(states(ops, "ext4"), {b"old", b"new"})
        self.assertIn(b"", states(ops, "strict"))

    def test_synced_data_is_never_dropped(self):
        ops = [Op("write", "conf", ino=0, data=b"new"), Op("fsync", "conf", ino=0),
               Op("write", "conf", ino=0, offset=3, data=b"er")]
        for model in powercut.MODELS:
            self.assertEqual(states(ops, model), {b"old", b"new", b"newer"})

    def test_hex_strings(self):
        self.assertEqual(powercut.arg_text(r'"\x63\x6f\x6e\x66"'), "conf")
        self.assertEqual(powercut.all_data(r'[{iov_base="\x61", iov_len=1}, '
                                           r'{iov_base="\x62", iov_len=1}]'), b"ab")
        self.assertEqual(powercut.plain_fd_paths(r"write(3<\x2f\x61>, ..."),
                         "write(3</a>, ...")

    def test_write_by_another_thread_or_child_finds_the_open_file(self):
        position = {(10, 21): [5, 0, False], (10, 3): [6, 0, False]}
        entry = powercut.find_position(position, (11, 21), 5)   # other thread
        self.assertIs(entry, position[(10, 21)])
        entry = powercut.find_position(position, (12, 1), 6)    # child, fd moved
        self.assertIs(entry, position[(10, 3)])
        self.assertIsNone(powercut.find_position(position, (13, 4), 99))

    def test_large_overwrite_can_be_half_on_disk(self):
        ops = powercut.split_writes(
            [Op("write", "conf", ino=0, data=b"NEW")], 2)
        self.assertEqual([op.data for op in ops], [b"NE", b"W"])
        self.assertEqual(ops[1].offset, 2)
        for model in powercut.MODELS:
            self.assertIn(b"NEd", states(ops, model))


if __name__ == "__main__":
    unittest.main()
