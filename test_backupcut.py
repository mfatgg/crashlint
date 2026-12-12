import unittest

import backupcut


def view(**files):
    return ({k: v for k, v in files.items()}, set(), {})


class MixedTest(unittest.TestCase):
    def test_split_takes_early_names_from_early_view(self):
        early, late = view(a=b"1", b=b"1"), view(a=b"2", b=b"2")
        files, _dirs, _modes = backupcut.mixed(early, late, "b")
        self.assertEqual(files, {"a": b"1", "b": b"2"})

    def test_file_deleted_later_is_missing_when_read_late(self):
        early, late = view(a=b"1", j=b"x"), view(a=b"2")
        files, _dirs, _modes = backupcut.mixed(early, late, "j")
        self.assertEqual(files, {"a": b"1"})


class StatesTest(unittest.TestCase):
    def test_snapshot_has_one_state_per_moment(self):
        views = [view(a=b"1"), view(a=b"2"), view(a=b"3")]
        self.assertEqual(len(list(backupcut.backup_states(views, "snapshot"))), 3)

    def test_copy_adds_mixed_states(self):
        views = [view(a=b"1", b=b"1"), view(a=b"2", b=b"2")]
        states = [s for _, _, _, s in backupcut.backup_states(views, "copy")]
        self.assertIn({"a": b"1", "b": b"2"}, [s[0] for s in states])


class MomentsTest(unittest.TestCase):
    def test_no_limit_keeps_all(self):
        self.assertEqual(backupcut.moments(5, 0), [0, 1, 2, 3, 4])

    def test_limit_keeps_both_ends(self):
        chosen = backupcut.moments(101, 5)
        self.assertEqual(chosen, [0, 25, 50, 75, 100])


if __name__ == "__main__":
    unittest.main()
