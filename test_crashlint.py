"""Tests for crashlint: synthetic strace logs with known answers."""
import unittest

import crashlint

W = "/data"


def kinds(log, existing=()):
    calls = crashlint.parse(log.strip().splitlines())
    found = crashlint.analyse(calls, W, set(existing), "/data")
    return sorted((f.kind, f.path) for f in found)


class CrashlintTest(unittest.TestCase):
    def test_truncate_rewrite(self):
        log = '''
1 openat(AT_FDCWD</data>, "conf", O_WRONLY|O_CREAT|O_TRUNC, 0666) = 3</data/conf>
1 write(3</data/conf>, ""..., 4) = 4
1 close(3</data/conf>) = 0
'''
        self.assertEqual(kinds(log, ["/data/conf"]),
                         [("TRUNCATE-REWRITE", "/data/conf")])

    def test_new_file_unsynced(self):
        log = '''
1 openat(AT_FDCWD</data>, "key", O_WRONLY|O_CREAT|O_TRUNC, 0600) = 3</data/key>
1 write(3</data/key>, ""..., 4) = 4
'''
        self.assertEqual(kinds(log), [("NEW-UNSYNCED", "/data/key")])

    def test_rename_unsynced(self):
        log = '''
1 openat(AT_FDCWD</data>, "conf.tmp", O_WRONLY|O_CREAT|O_EXCL, 0600) = 4</data/conf.tmp>
1 write(4</data/conf.tmp>, ""..., 4) = 4
1 rename("conf.tmp", "conf") = 0
'''
        self.assertEqual(kinds(log, ["/data/conf"]),
                         [("RENAME-UNSYNCED", "/data/conf")])

    def test_atomic_replace_is_clean(self):
        log = '''
1 openat(AT_FDCWD</data>, "conf.tmp", O_WRONLY|O_CREAT|O_EXCL, 0600) = 4</data/conf.tmp>
1 write(4</data/conf.tmp>, ""..., 4) = 4
1 fsync(4</data/conf.tmp>) = 0
1 rename("conf.tmp", "conf") = 0
1 openat(AT_FDCWD</data>, ".", O_RDONLY|O_DIRECTORY) = 5</data>
1 fsync(5</data>) = 0
'''
        self.assertEqual(kinds(log, ["/data/conf"]), [])

    def test_missing_directory_sync(self):
        log = '''
1 openat(AT_FDCWD</data>, "conf.tmp", O_WRONLY|O_CREAT|O_EXCL, 0600) = 4</data/conf.tmp>
1 write(4</data/conf.tmp>, ""..., 4) = 4
1 fdatasync(4</data/conf.tmp>) = 0
1 renameat2(AT_FDCWD</data>, "conf.tmp", AT_FDCWD</data>, "conf", 0) = 0
'''
        self.assertEqual(kinds(log, ["/data/conf"]),
                         [("DIR-UNSYNCED", "/data/conf")])

    def test_overwrite_in_place_and_append(self):
        log = '''
1 openat(AT_FDCWD</data>, "db", O_RDWR) = 3</data/db>
1 pwrite64(3</data/db>, ""..., 4, 0) = 4
1 fsync(3</data/db>) = 0
1 openat(AT_FDCWD</data>, "log", O_WRONLY|O_APPEND) = 4</data/log>
1 write(4</data/log>, ""..., 4) = 4
1 fsync(4</data/log>) = 0
'''
        self.assertEqual(kinds(log, ["/data/db", "/data/log"]),
                         [("OVERWRITE-INPLACE", "/data/db")])

    def test_unfinished_lines_and_other_dirs(self):
        log = '''
7 openat(AT_FDCWD</data>, "a", O_WRONLY|O_CREAT, 0600 <unfinished ...>
8 openat(AT_FDCWD</tmp>, "x", O_WRONLY|O_CREAT, 0600) = 3</tmp/x>
7 <... openat resumed>) = 3</data/a>
7 write(3</data/a>, ""..., 1) = 1
8 write(3</tmp/x>, ""..., 1) = 1
7 sync() = 0
'''
        self.assertEqual(kinds(log), [])

    def test_failed_calls_are_ignored(self):
        log = '''
1 openat(AT_FDCWD</data>, "conf", O_WRONLY|O_TRUNC) = -1 EACCES (Permission denied)
'''
        self.assertEqual(kinds(log, ["/data/conf"]), [])


if __name__ == "__main__":
    unittest.main()
