import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from awqm import fs_safe


class AtomicWriteTests(unittest.TestCase):
    def test_windows_temporary_lock_retries_then_replaces_utf8(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "상태.json"
            path.write_bytes(b"old")
            replace = fs_safe.os.replace
            sources = []
            def flaky(src, dst):
                sources.append(src)
                self.assertTrue(src.name.endswith(".awqm.tmp"))
                self.assertEqual(path.read_bytes(), b"old")
                if len(sources) < 3:
                    error = PermissionError("synthetic sharing violation")
                    error.winerror = 32
                    raise error
                replace(src, dst)
            with (patch.object(fs_safe, "_WINDOWS", True),
                  patch.object(fs_safe.os, "replace", side_effect=flaky),
                  patch.object(fs_safe, "sleep") as sleep):
                fs_safe.atomic_write_text(path, "이지역 연결 정상")
            self.assertEqual(path.read_text(encoding="utf-8"), "이지역 연결 정상")
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [.05, .15])
            self.assertEqual(len(set(sources)), 1)
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_permanent_failure_never_overwrites_existing_file(self):
        for windows, error, attempts in ((True, PermissionError("synthetic"), 4),
                                         (False, PermissionError("synthetic"), 1),
                                         (True, FileNotFoundError("synthetic"), 1)):
            with self.subTest(windows=windows, error=type(error)):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "status.json"
                    path.write_bytes(b"original")
                    with (patch.object(fs_safe, "_WINDOWS", windows),
                          patch.object(fs_safe.os, "replace", side_effect=error) as replace,
                          patch.object(fs_safe, "sleep")):
                        with self.assertRaises(type(error)):
                            fs_safe.atomic_write_bytes(path, b"replacement")
                    self.assertEqual(replace.call_count, attempts)
                    self.assertEqual(path.read_bytes(), b"original")
                    self.assertEqual(list(path.parent.iterdir()), [path])

    def test_stream_configures_present_stream_and_handles_service_without_it(self):
        stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
        try:
            fs_safe.configure_utf8_output(stream, None, object())
            stream.write("무선")
            stream.flush()
            self.assertEqual(stream.buffer.getvalue(), "무선".encode("utf-8"))
        finally:
            stream.close()

    def test_maintenance_json_is_strict_and_atomic(self):
        from awqm.maintenance import write_json
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "status.json"
            write_json(path, {"상태": "대기"})
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                write_json(path, {"수치": float("nan")})
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(list(path.parent.iterdir()), [path])


class StaleTemporaryTests(unittest.TestCase):
    def test_removes_only_old_owned_regular_file_in_explicit_directory(self):
        import os
        from time import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / (".awqm-" + "a" * 32 + ".awqm.tmp")
            active = root / (".awqm-" + "b" * 32 + ".awqm.tmp")
            recent = root / (".awqm-" + "c" * 32 + ".awqm.tmp")
            other = root / "third-party.awqm.tmp"
            db = root / "core.db"
            nested = root / "nested"
            nested.mkdir()
            child = nested / old.name
            link = root / (".awqm-" + "d" * 32 + ".awqm.tmp")
            for path in (old, active, recent, other, db, child):
                path.write_bytes(b"safe fixture")
            try:
                os.link(db, link)
            except OSError:
                link = None
            now = time() + 7200
            for path in (old, active, other, db, child):
                os.utime(path, (now-3800, now-3800))
            os.utime(recent, (now-10, now-10))
            if link:
                os.utime(link, (now-3800, now-3800))
            with patch.object(fs_safe, "_ACTIVE_TEMPS", {active.resolve()}):
                self.assertEqual(fs_safe.cleanup_stale_temp_files([root], now=now), 1)
            self.assertFalse(old.exists())
            self.assertTrue(all(path.exists() for path in (active, recent, other, db, child)))
            if link:
                self.assertTrue(link.exists())

    def test_symlinks_and_locked_files_are_not_removed(self):
        from time import time
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root / "core.db"
            outside.write_bytes(b"not a temp")
            alias = root / (".awqm-" + "e" * 32 + ".awqm.tmp")
            try:
                alias.symlink_to(outside)
            except (OSError, NotImplementedError):
                alias = None
            locked = root / (".awqm-" + "f" * 32 + ".awqm.tmp")
            locked.write_bytes(b"locked")
            with patch.object(Path, "unlink", side_effect=PermissionError("synthetic")) as unlink:
                self.assertEqual(fs_safe.cleanup_stale_temp_files([root], now=time()+7200), 0)
                self.assertEqual(unlink.call_count, 1)
            self.assertTrue(locked.exists())
            self.assertTrue(outside.exists())
            if alias:
                self.assertTrue(alias.is_symlink())
