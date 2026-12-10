"""Host distribution regressions; never execute PPC binaries."""

import contextlib
import csv
import errno
import importlib.util
import io
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tls_fixture import create_certificate, openssl_executable, tls_server

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import tiger_distribution as distribution  # noqa: E402 -- standalone scripts
import tiger_provenance as provenance  # noqa: E402 -- standalone scripts
import tiger_terminfo as terminfo  # noqa: E402 -- standalone scripts
from tiger_macho import MachO  # noqa: E402 -- standalone scripts
from validation_evidence import atomic_json  # noqa: E402 -- standalone scripts
from verified_sources import file_hash  # noqa: E402 -- standalone scripts


def load_script(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


portable = load_script("package-tiger-portable")
tiger = load_script("tiger")
CPP = {
    "googletest": "LICENSE",
    "json": "LICENSE.MIT",
    "tomlplusplus": "LICENSE",
    "json-schema-validator": "LICENSE",
}
RUNTIME = {
    "legacy-support": "LICENSE",
    "zlib": "LICENSE",
    "openssl": "LICENSE.txt",
    "curl": "COPYING",
    "ncurses": "COPYING",
    "libedit": "COPYING",
}


class DistributionFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="codet-distribution-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.deps = self.root / ".deps"
        env = patch.dict(os.environ, CODET_DEPENDENCY_ROOT=str(self.deps))
        env.start()
        self.addCleanup(env.stop)
        self.write("LICENSE.md", "application license")
        shutil.copytree(ROOT / "licenses", self.root / "licenses")
        self.write("dependencies.lock.json", "{}")
        self.ca, _ = create_certificate(self.root)
        self.write(
            "tiger-dependencies.lock.json",
            json.dumps(
                dict(
                    format=1, dependencies=[], patches=[],
                    ca_bundle=dict(
                        version="fixture",
                        url="https://fixture.invalid/mozilla.pem",
                        sha256=file_hash(self.ca),
                        license="MPL-2.0",
                    )
                )
            ),
        )
        for name, relative in CPP.items():
            self.write(".deps/" + name + "/" + relative, name + " notice")
        for name, relative in RUNTIME.items():
            self.write(".deps/tiger-" + name + "/" + relative, name + " notice")
        self.sqlite = "/*\n** The author disclaims copyright to this source code.\n** May you do good and not evil.\n** May you share freely.\n"
        self.write(
            ".deps/tiger-sqlite/sqlite3.h",
            self.sqlite
            + "*************************************************************************\n** Unrelated API documentation.\n*/\n",
        )
        for name in distribution.DOCUMENTS:
            self.write("docs/" + name, name + " frozen")
        self.write("scripts/tiger-acceptance.sh", "#!/bin/sh\nexit 0\n")
        self.write("tests/fixtures/events-v1.jsonl", "{}\n")
        self.write("CMakeLists.txt", "cmake_minimum_required(VERSION 3.20)\n")
        self.write("src/modern/fixture.cpp", "int frozen;\n")
        self.write(
            "build/tiger-sysroot/manifest.json",
            json.dumps(dict(sysroot_format=2, recipe=dict(dependencies=[], patches=[]),
                            prefix="/opt/tigr", terminfo=dict(
                                layout="hex", excluded_aliases=["x/xterm-broken"]))),
        )
        for name in terminfo.REQUIRED:
            self.write("build/tiger-sysroot/opt/tigr/share/terminfo/" + name, "terminal")
        self.write("build/tiger-sysroot/opt/tigr/share/terminfo/45/Eterm", "X terminal")
        self.write("build/tiger-sysroot/opt/tigr/share/terminfo/65/eterm", "Emacs terminal")
        self.write("build/tiger-sysroot/opt/tigr/share/terminfo/78/xterm-color", "color capabilities")
        self.write("build/tiger-sysroot/opt/tigr/share/terminfo/73/screen-fixture", "color capabilities")
        self.write("build/tiger-sysroot/opt/tigr/share/terminfo/72/rxvt", "hex entry")

        def git(argv, **kwargs):
            if "rev-parse" in argv:
                return "f" * 40 + "\n"
            if "show" in argv:
                return "1600000000\n"
            return b"frozen patch\n"

        self.git = git
        with patch.object(provenance.subprocess, "check_output", side_effect=git):
            self.folder = provenance.prepare(self.root, self.deps, "sha256:" + "d" * 64)
        record = json.loads((self.folder / "provenance.json").read_text())
        (self.folder / "native").mkdir()
        for name in provenance.BINARIES:
            (self.folder / "native" / name).write_bytes(struct.pack(">IIII", 0xFEEDFACE, 18, 9, 2))
        configuration = {}
        for name in sorted(provenance.CONFIGURATION):
            path = self.folder / "native" / name
            path.write_text(name + " frozen")
            configuration[name] = provenance.store(self.folder, path.read_bytes())
        tools = {
            name: dict(path="/toolchain/" + name, sha256="a" * 64, version="fixture version")
            for name in ("gcc", "g++", "cmake", "make")
        }
        record.update(
            status="built",
            build_timeout=1800,
            after=record["before"],
            configuration=configuration,
            compilers={name: tools[name] for name in ("gcc", "g++")},
            build_tools={name: tools[name] for name in ("cmake", "make")},
            commands=[
                dict(argv=["cmake", "configure"], exit=0, outcome="passed", timeout=600),
                dict(argv=["cmake", "build"], exit=0, outcome="passed", timeout=1800),
            ],
            outputs={
                name: file_hash(self.folder / "native" / name) for name in provenance.BINARIES
            },
        )
        atomic_json(self.folder / "provenance.json", record)
        atomic_json(
            self.root / "build/tiger-current.json",
            dict(build_id=self.folder.name, sha256=file_hash(self.folder / "provenance.json")),
        )
        self.record = record
        self.verification = dict(
            build_id=self.folder.name,
            build_provenance_sha256=file_hash(self.folder / "provenance.json"),
            binaries=[dict(name=name, sha256=digest) for name, digest in record["outputs"].items()],
            runtime_libraries=[],
        )
        (self.folder / "verification.json").write_text(json.dumps(self.verification))
        (self.root / "build/dist").mkdir()
        self.archive = self.root / "build/dist/codet-tiger-ppc-portable.tar.gz"
        self.checksum = self.archive.with_name(self.archive.name + ".sha256")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def package(self, *args):
        def output(*command):
            self.assertTrue(str(command[0]).endswith("otool"))
            return "fixture:\n" if command[1] == "-L" else ""

        with (
            patch.object(portable, "ROOT", self.root),
            patch.object(portable, "output", side_effect=output),
            patch.object(sys, "argv", ["portable", "--ca-bundle", str(self.ca), *args]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            portable.main()


class TerminfoStaging(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="codet-terminfo-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "native-tic"
        self.destination = self.root / "sysroot-terminfo"
        for name in terminfo.REQUIRED:
            leaf = Path(name).name
            path = name if leaf in ("Eterm", "eterm") else Path(leaf[0]) / leaf
            self.write(path, leaf.encode())

    def write(self, name, data):
        file = self.source / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)

    def test_staging_separates_initials_and_resolves_aliases_before_copy(self):
        (self.source / "s/screen-alias").symlink_to("../x/xterm-color")
        (self.source / "x/xterm-broken").symlink_to("xterm-missing")
        excluded = terminfo.normalize_terminfo(self.source, self.destination)
        self.assertEqual(excluded, ["x/xterm-broken"])
        for name, data in {
            "45/Eterm": b"Eterm", "65/eterm": b"eterm", "73/screen-alias": b"xterm-color",
        }.items():
            entry = self.destination / name
            self.assertFalse(entry.is_symlink())
            self.assertEqual(entry.read_bytes(), data)

    def test_misplaced_and_colliding_entries_fail(self):
        for path, expected in (
            ("root-entry", "Unexpected Tiger terminfo path"),
            ("x/nested/entry", "Unexpected Tiger terminfo path"),
            ("78/xterm", "Conflicting Tiger terminfo entry"),
        ):
            with self.subTest(path=path):
                self.write(path, b"unexpected")
                with self.assertRaisesRegex(ValueError, expected):
                    terminfo.normalize_terminfo(self.source, self.destination)
                (self.source / path).unlink()
                if path.startswith("x/nested/"):
                    (self.source / "x/nested").rmdir()
                shutil.rmtree(self.destination)

    def test_layout_comes_from_ncurses_config_and_is_required_for_portable(self):
        header = self.root / "ncurses_cfg.h"
        header.write_text("/* #undef MIXEDCASE_FILENAMES */\n")
        self.assertEqual(terminfo.ncurses_layout(header), "hex")
        header.write_text("#define MIXEDCASE_FILENAMES 1\n")
        layout = terminfo.ncurses_layout(header)
        self.assertEqual(layout, "letter")
        for manifest in ({}, {"terminfo": {"layout": layout, "excluded_aliases": []}}):
            with self.subTest(manifest=manifest):
                with self.assertRaisesRegex(ValueError, "Rebuild with python3 scripts/tiger.py sysroot"):
                    terminfo.portable_terminfo(manifest)


class PortablePackaging(DistributionFixture):
    def test_archive_uses_verified_hex_terminfo_and_source_relative_alias_report(self):
        self.write("build/tiger-sysroot/opt/tigr/share/terminfo/78/.DS_Store", "Finder metadata")
        self.package()
        with tarfile.open(self.archive) as archive:
            root = "codet-tiger/share/terminfo/"
            for path, expected in (
                ("78/xterm-color", b"color capabilities"),
                ("73/screen-fixture", b"color capabilities"),
                ("72/rxvt", b"hex entry"),
                ("45/Eterm", b"X terminal"),
                ("65/eterm", b"Emacs terminal"),
            ):
                with self.subTest(path=path):
                    member = archive.getmember(root + path)
                    self.assertTrue(member.isfile())
                    self.assertEqual(archive.extractfile(member).read(), expected)
            self.assertNotIn(root + "x/xterm-color", archive.getnames())
            self.assertNotIn(root + "78/xterm-broken", archive.getnames())
            self.assertNotIn(root + "78/.DS_Store", archive.getnames())
            report = json.load(archive.extractfile("codet-tiger/portable-verification.json"))
            self.assertEqual(report["terminfo_layout"], "hex")
            self.assertEqual(report["excluded_terminfo_aliases"], ["x/xterm-broken"])

    def test_both_variants_use_complete_frozen_notices_and_sources(self):
        extra = self.write("extra/runtime.txt", "additional notice")
        self.package("--extra-license", str(extra))
        with tarfile.open(self.archive) as archive:
            for name in CPP:
                self.assertEqual(
                    archive.extractfile("codet-tiger/licenses/" + name + ".txt").read(),
                    (name + " notice").encode(),
                )
            for name, relative in RUNTIME.items():
                self.assertEqual(
                    archive.extractfile("codet-tiger/licenses/" + name + "-" + relative).read(),
                    (name + " notice").encode(),
                )
            for name in (
                "gcc-GPL-3.0.txt",
                "gcc-Runtime-Library-Exception-3.1.txt",
                "mozilla-MPL-2.0.txt",
            ):
                self.assertGreater(
                    len(archive.extractfile("codet-tiger/licenses/" + name).read()), 1000
                )
            notice = archive.extractfile("codet-tiger/licenses/sqlite-NOTICE.txt").read()
            self.assertIn(b"disclaims copyright", notice)
            self.assertNotIn(b"API documentation", notice)
            report = json.load(archive.extractfile("codet-tiger/portable-verification.json"))
            self.assertEqual(report["source_commit"], "f" * 40)
            self.assertEqual(
                archive.extractfile("codet-tiger/SOURCE.patch").read(), b"frozen patch\n"
            )
            self.assertIn(b"${TERMINFO:-", archive.extractfile("codet-tiger/codet").read())
        self.assertTrue(self.checksum.read_text().startswith(file_hash(self.archive)))
        with (
            patch.object(tiger, "ROOT", self.root),
            patch.object(tiger, "docker"),
            patch.object(sys, "argv", ["tiger", "package"]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            tiger.main()
        with tarfile.open(self.root / "build/dist/codet-tiger-ppc.tar.gz") as archive:
            self.assertIn("codet-tiger/licenses/legacy-support-LICENSE", archive.getnames())
            self.assertIn(
                "codet-tiger/licenses/gcc-Runtime-Library-Exception-3.1.txt", archive.getnames()
            )

    def test_every_missing_or_empty_notice_fails_before_build_inputs_are_accepted(self):
        self.archive.write_bytes(b"previous")
        self.checksum.write_bytes(b"previous checksum")
        paths = [self.deps / name / relative for name, relative in CPP.items()]
        paths += [self.deps / ("tiger-" + name) / relative for name, relative in RUNTIME.items()]
        paths += [
            self.root / "licenses" / name
            for name in (
                "gcc-GPL-3.0.txt",
                "gcc-Runtime-Library-Exception-3.1.txt",
                "mozilla-MPL-2.0.txt",
            )
        ]
        for path in paths:
            original = path.read_bytes()
            for invalid in (None, b"", b" \n\t"):
                with self.subTest(path=path, invalid=invalid):
                    if invalid is None:
                        path.unlink()
                    else:
                        path.write_bytes(invalid)
                    try:
                        with self.assertRaisesRegex(ValueError, "required distribution input"):
                            distribution.distribution_inputs(self.root, self.deps)
                        self.assertEqual(self.archive.read_bytes(), b"previous")
                        self.assertEqual(self.checksum.read_bytes(), b"previous checksum")
                    finally:
                        path.write_bytes(original)
        sqlite = self.deps / "tiger-sqlite/sqlite3.h"
        sqlite.unlink()
        with self.assertRaisesRegex(ValueError, "sqlite3.h"):
            distribution.required_notices(self.root, self.deps)

    def test_packaging_at_another_checkout_uses_build_time_documents(self):
        self.write("docs/MODERN-AGENT.md", "changed after build")
        self.write("scripts/tiger-acceptance.sh", "changed script")
        self.package()
        with tarfile.open(self.archive) as archive:
            self.assertEqual(
                archive.extractfile("codet-tiger/MODERN-AGENT.md").read(), b"MODERN-AGENT.md frozen"
            )
            self.assertEqual(
                archive.extractfile("codet-tiger/tiger-acceptance.sh").read(),
                b"#!/bin/sh\nexit 0\n",
            )

    def test_stale_binary_archive_or_verification_preserves_previous_outputs(self):
        self.archive.write_bytes(b"previous")
        self.checksum.write_bytes(b"previous checksum")
        source = self.folder / "native/codet"
        original = source.read_bytes()
        source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "binary changed"):
            self.package()
        source.write_bytes(original)
        data = self.folder / "inputs" / self.record["distribution"]["MODERN-AGENT.md"]
        data.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "archived input changed"):
            self.package()
        self.assertEqual(self.archive.read_bytes(), b"previous")
        self.assertEqual(self.checksum.read_bytes(), b"previous checksum")

    def test_certificates_and_expected_digest_are_both_checked(self):
        distribution.validate_ca(self.root, self.ca)
        wrong = self.write(
            "wrong.pem",
            "-----BEGIN CERTIFICATE-----\nnot a certificate\n-----END CERTIFICATE-----\n",
        )
        with self.assertRaisesRegex(ValueError, "pinned Mozilla digest"):
            distribution.validate_ca(self.root, wrong)
        identity = dict(sha256=file_hash(wrong))
        with self.assertRaisesRegex(ValueError, "Invalid Mozilla PEM"):
            distribution.validate_ca(self.root, wrong, identity)

    def test_archive_is_reproducible_and_publication_failure_rolls_back(self):
        self.package()
        before = self.archive.read_bytes()
        sum_before = self.checksum.read_bytes()
        os.utime(self.folder / "native/codet", (1, 1))
        self.package()
        self.assertEqual(self.archive.read_bytes(), before)
        real = os.replace
        extra = self.write("extra/notice.txt", "new notice")

        def replace(source, target):
            if Path(target).name == "current":
                raise OSError("publish fault")
            return real(source, target)

        with (
            patch.object(distribution.os, "replace", side_effect=replace),
            self.assertRaisesRegex(OSError, "publish fault"),
        ):
            self.package("--extra-license", str(extra))
        self.assertEqual(self.archive.read_bytes(), before)
        self.assertEqual(self.checksum.read_bytes(), sum_before)


class ArchivePublication(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.archive = self.root / "codet.tar.gz"
        self.checksum = self.root / (self.archive.name + ".sha256")
        self.old = self.root / "old"
        self.new = self.root / "new"
        self.old.write_bytes(b"old archive")
        self.new.write_bytes(b"new archive")

    def check_pair(self, archive, content):
        self.assertEqual(archive.read_bytes(), content)
        self.assertEqual(archive.with_name(archive.name + ".sha256").read_text(),
                         file_hash(archive) + "  " + self.archive.name + "\n")

    def test_sync_path_requests_full_flush_for_files_and_directories(self):
        command = object()
        for path in (self.old, self.root):
            with (
                self.subTest(path=path),
                patch.object(distribution.fcntl, "F_FULLFSYNC", command, create=True),
                patch.object(distribution.fcntl, "fcntl") as full_sync,
                patch.object(distribution.os, "fsync") as sync,
            ):
                distribution.sync_path(path)
                descriptor = full_sync.call_args.args[0]
                full_sync.assert_called_once_with(descriptor, command)
                sync.assert_not_called()
                with self.assertRaises(OSError) as error:
                    os.fstat(descriptor)
                self.assertEqual(error.exception.errno, errno.EBADF)

    def test_sync_path_falls_back_when_full_flush_is_unavailable(self):
        with (
            patch.object(distribution, "fcntl", object()),
            patch.object(distribution.os, "fsync") as sync,
        ):
            distribution.sync_path(self.root)
            sync.assert_called_once()

        unsupported = {errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOTTY, errno.ENOSYS}
        for code in sorted(unsupported):
            with (
                self.subTest(code=code),
                patch.object(distribution.fcntl, "F_FULLFSYNC", object(), create=True),
                patch.object(distribution.fcntl, "fcntl", side_effect=OSError(code, "unsupported")) as full_sync,
                patch.object(distribution.os, "fsync") as sync,
            ):
                distribution.sync_path(self.root)
                sync.assert_called_once_with(full_sync.call_args.args[0])

    def test_sync_path_propagates_full_flush_and_fallback_errors(self):
        io_error = OSError(errno.EIO, "fixture I/O error")
        unsupported = OSError(errno.ENOTSUP, "fixture full flush unsupported")
        for full_error, fallback_error in ((io_error, None), (unsupported, io_error)):
            with (
                self.subTest(fallback=fallback_error is not None),
                patch.object(distribution.fcntl, "F_FULLFSYNC", object(), create=True),
                patch.object(distribution.fcntl, "fcntl", side_effect=full_error) as full_sync,
                patch.object(distribution.os, "fsync", side_effect=fallback_error) as sync,
            ):
                with self.assertRaises(OSError) as error:
                    distribution.sync_path(self.old)
                self.assertIs(error.exception, io_error)
                descriptor = full_sync.call_args.args[0]
                if fallback_error is None:
                    sync.assert_not_called()
                else:
                    sync.assert_called_once_with(descriptor)
                with self.assertRaises(OSError) as closed:
                    os.fstat(descriptor)
                self.assertEqual(closed.exception.errno, errno.EBADF)

    def test_retention_keeps_current_and_previous_and_expires_reader_grace(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        store = pinned.parent.parent
        distribution.publish_archive(self.new, self.archive)
        previous = self.archive.resolve(strict=True)
        now = pinned.parent.stat().st_mtime + 60
        grace = distribution.GENERATION_GRACE
        stale = store / ".stage-abandoned"
        stale.mkdir()
        os.utime(stale, (now - grace - 30, now - grace - 30))
        unknown = store / ("a" * 64)
        unknown.mkdir()
        (unknown / "non-package-file").write_text("keep")
        os.utime(unknown, (now - grace - 30, now - grace - 30))
        linked_stage = store / ".stage-link"
        linked_stage.symlink_to(unknown, target_is_directory=True)
        with patch.object(distribution.time, "time", return_value=now):
            distribution.publish_archive(third, self.archive)
        self.check_pair(pinned, b"old archive")
        self.assertFalse(stale.exists())
        self.assertTrue(linked_stage.is_symlink())
        # Publishing the same generation still performs collection.
        with patch.object(distribution.time, "time", return_value=now + grace - 1):
            distribution.publish_archive(third, self.archive)
        self.check_pair(pinned, b"old archive")
        with patch.object(distribution.time, "time", return_value=now + grace + 1):
            distribution.publish_archive(third, self.archive)
        self.assertFalse(pinned.parent.exists())
        self.check_pair(previous, b"new archive")
        self.check_pair(self.archive, b"third archive")
        self.assertEqual((unknown / "non-package-file").read_text(), "keep")

    def test_dangling_previous_and_unreadable_entry_do_not_block_selection(self):
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        store = pinned.parent.parent
        previous = store / "previous"
        previous.symlink_to("0" * 64)
        stray = store / ("1" * 64)
        stray.mkdir()
        iterdir = Path.iterdir

        def unreadable(path):
            if path.name == stray.name:
                raise PermissionError("fixture unreadable generation")
            return iterdir(path)

        warning = io.StringIO()
        with patch.object(Path, "iterdir", unreadable), contextlib.redirect_stderr(warning):
            distribution.publish_archive(self.new, self.archive)
        self.assertIn(stray.name, warning.getvalue())
        self.assertEqual(os.readlink(previous), pinned.parent.name)
        self.check_pair(pinned, b"old archive")
        self.check_pair(self.archive, b"new archive")
        self.assertTrue(stray.is_dir())

    def test_grace_starts_after_an_interrupted_selection(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        store = pinned.parent.parent
        marker = distribution.retirement_marker(store, pinned.parent.name)
        distribution.publish_archive(self.new, self.archive)
        publish = distribution.replace_link

        def interrupted(scratch, destination, target):
            publish(scratch, destination, target)
            if destination.name == "current":
                raise OSError("injected interruption after selection")

        with (
            patch.object(distribution, "replace_link", side_effect=interrupted),
            self.assertRaisesRegex(OSError, "injected interruption"),
        ):
            distribution.publish_archive(third, self.archive)
        self.check_pair(self.archive, b"third archive")
        self.assertFalse(marker.exists())
        grace = distribution.GENERATION_GRACE
        now = pinned.parent.stat().st_mtime + grace + 60
        with patch.object(distribution.time, "time", return_value=now):
            distribution.publish_archive(third, self.archive)
        self.assertAlmostEqual(marker.stat().st_mtime, now, places=4)
        self.check_pair(pinned, b"old archive")
        with patch.object(distribution.time, "time", return_value=now + grace + 1):
            distribution.publish_archive(third, self.archive)
        self.assertFalse(pinned.parent.exists())
        self.assertFalse(marker.exists())

    def test_unreadable_retirement_and_reselection_get_fresh_grace(self):
        files = [self.old, self.new]
        for suffix in ("third", "fourth", "fifth"):
            path = self.root / suffix
            path.write_text(suffix)
            files.append(path)
        distribution.publish_archive(files[0], self.archive)
        pinned = self.archive.resolve(strict=True)
        marker = distribution.retirement_marker(pinned.parent.parent, pinned.parent.name)
        distribution.publish_archive(files[1], self.archive)
        inspect = distribution.archive_generation

        def unreadable(path, name):
            if path.name == pinned.parent.name:
                raise PermissionError("fixture unreadable retiring generation")
            return inspect(path, name)

        grace = distribution.GENERATION_GRACE
        now = pinned.parent.stat().st_mtime + grace + 60
        with (
            patch.object(distribution, "archive_generation", side_effect=unreadable),
            patch.object(distribution.time, "time", return_value=now),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            distribution.publish_archive(files[2], self.archive)
        self.check_pair(self.archive, b"third")
        self.assertFalse(marker.exists())
        with patch.object(distribution.time, "time", return_value=now):
            distribution.publish_archive(files[2], self.archive)
        self.assertTrue(marker.exists())
        self.check_pair(pinned, b"old archive")
        with patch.object(distribution.time, "time", return_value=now + grace + 60):
            distribution.publish_archive(files[0], self.archive)
            self.assertFalse(marker.exists())
            distribution.publish_archive(files[3], self.archive)
            distribution.publish_archive(files[4], self.archive)
        self.assertAlmostEqual(marker.stat().st_mtime, now + grace + 60, places=4)
        self.check_pair(pinned, b"old archive")

    def test_interrupted_selection_defers_generation_pruning(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        distribution.publish_archive(self.new, self.archive)
        current = self.archive.resolve(strict=True)
        marker = distribution.retirement_marker(pinned.parent.parent, pinned.parent.name)
        marker.touch()
        os.utime(marker, (0, 0))
        publish = distribution.replace_link

        def interrupted(scratch, destination, target):
            if destination.name == "current":
                raise OSError("injected interruption before selection")
            publish(scratch, destination, target)

        with patch.object(distribution, "replace_link", side_effect=interrupted):
            with self.assertRaisesRegex(OSError, "injected interruption"):
                distribution.publish_archive(third, self.archive)
        self.assertEqual(self.archive.resolve(strict=True), current)
        self.assertFalse(marker.exists())
        os.utime(pinned.parent, (0, 0))
        distribution.publish_archive(self.new, self.archive)
        self.check_pair(pinned, b"old archive")
        distribution.publish_archive(third, self.archive)
        self.check_pair(current, b"new archive")
        self.check_pair(self.archive, b"third archive")

    def test_handoff_clears_stale_markers_for_both_protected_generations(self):
        third, fourth, fifth = (self.root / label for label in ("third", "fourth", "fifth"))
        for path in (third, fourth, fifth):
            path.write_text(path.name)
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        store = pinned.parent.parent
        distribution.publish_archive(self.new, self.archive)
        distribution.publish_archive(third, self.archive)
        former_current = self.archive.resolve(strict=True)
        former_marker = distribution.retirement_marker(store, former_current.parent.name)
        marker = distribution.retirement_marker(store, pinned.parent.name)
        first_stamp = marker.stat().st_mtime
        grace = distribution.GENERATION_GRACE

        # Simulate a publisher that selects a generation without clearing either marker.
        former_marker.touch()
        os.utime(former_marker, (first_stamp, first_stamp))
        with tempfile.TemporaryDirectory(dir=store) as scratch:
            distribution.replace_link(Path(scratch), store / "previous", former_current.parent.name)
            distribution.replace_link(Path(scratch), store / "current", pinned.parent.name)

        now = first_stamp + grace + 60
        with patch.object(distribution.time, "time", return_value=now):
            distribution.publish_archive(fourth, self.archive)
        self.check_pair(pinned, b"old archive")
        self.check_pair(former_current, b"third")
        self.assertFalse(marker.exists())
        self.assertAlmostEqual(former_marker.stat().st_mtime, now, places=4)
        with patch.object(distribution.time, "time", return_value=now + 1):
            distribution.publish_archive(fifth, self.archive)
        self.assertAlmostEqual(marker.stat().st_mtime, now + 1, places=4)
        with patch.object(distribution.time, "time", return_value=now + grace):
            distribution.publish_archive(fifth, self.archive)
        self.check_pair(pinned, b"old archive")
        with patch.object(distribution.time, "time", return_value=now + grace + 2):
            distribution.publish_archive(fifth, self.archive)
        self.assertFalse(pinned.parent.exists())

    def test_newer_legacy_directory_stamp_restarts_grace(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        marker = distribution.retirement_marker(pinned.parent.parent, pinned.parent.name)
        distribution.publish_archive(self.new, self.archive)
        distribution.publish_archive(third, self.archive)
        grace = distribution.GENERATION_GRACE
        now = marker.stat().st_mtime + grace + 60
        os.utime(pinned.parent, (now - 1, now - 1))
        with patch.object(distribution.time, "time", return_value=now):
            distribution.publish_archive(third, self.archive)
        self.assertAlmostEqual(marker.stat().st_mtime, now, places=4)
        with patch.object(distribution.time, "time", return_value=now + grace - 1):
            distribution.publish_archive(third, self.archive)
        self.check_pair(pinned, b"old archive")
        with patch.object(distribution.time, "time", return_value=now + grace + 1):
            distribution.publish_archive(third, self.archive)
        self.assertFalse(pinned.parent.exists())

    def test_collection_removes_only_well_formed_orphan_markers(self):
        distribution.publish_archive(self.old, self.archive)
        store = self.archive.resolve(strict=True).parent.parent
        orphan, nonempty, linked, directory = (
            distribution.retirement_marker(store, char * 64) for char in "0123"
        )
        orphan.touch()
        nonempty.write_text("preserve")
        linked.symlink_to(nonempty)
        directory.mkdir()
        unknown = store / ".retired-unrecognized"
        unknown.touch()
        distribution.publish_archive(self.new, self.archive)
        self.assertFalse(orphan.exists())
        self.assertEqual(nonempty.read_text(), "preserve")
        self.assertTrue(linked.is_symlink())
        self.assertTrue(directory.is_dir())
        self.assertTrue(unknown.is_file())

    def test_reselection_clears_malformed_markers_on_the_protected_pair(self):
        distribution.publish_archive(self.old, self.archive)
        previous = self.archive.resolve(strict=True)
        distribution.publish_archive(self.new, self.archive)
        current = self.archive.resolve(strict=True)
        store = current.parent.parent
        prior_marker = distribution.retirement_marker(store, previous.parent.name)
        current_marker = distribution.retirement_marker(store, current.parent.name)
        prior_marker.write_text("malformed retirement")
        current_marker.symlink_to(previous)

        distribution.publish_archive(self.new, self.archive)

        self.assertFalse(prior_marker.exists())
        self.assertFalse(os.path.lexists(current_marker))
        self.check_pair(previous, b"old archive")
        self.check_pair(self.archive, b"new archive")

    def test_marker_directories_are_reported_without_blocking_selection(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        previous = self.archive.resolve(strict=True)
        distribution.publish_archive(self.new, self.archive)
        current = self.archive.resolve(strict=True)
        store = current.parent.parent
        markers = [
            distribution.retirement_marker(store, digest)
            for digest in (previous.parent.name, current.parent.name, file_hash(third))
        ]
        for marker in markers:
            marker.mkdir()
            (marker / "keep").write_text("sentinel")

        warning = io.StringIO()
        with contextlib.redirect_stderr(warning):
            distribution.publish_archive(third, self.archive)

        self.check_pair(previous, b"old archive")
        self.check_pair(current, b"new archive")
        self.check_pair(self.archive, b"third archive")
        for marker in markers:
            self.assertIn(f"{marker.name}: is a directory", warning.getvalue())
            self.assertEqual((marker / "keep").read_text(), "sentinel")

    def test_partial_prune_is_retried_without_blocking_reselection(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        store, digest = pinned.parent.parent, pinned.parent.name
        marker = distribution.retirement_marker(store, digest)
        prefix = ".pruning-" + digest
        generation_status = pinned.parent.stat()
        distribution.publish_archive(self.new, self.archive)
        previous = self.archive.resolve(strict=True)
        distribution.publish_archive(third, self.archive)
        grace_end = marker.stat().st_mtime + distribution.GENERATION_GRACE + 1
        unlink = os.unlink

        def partial(path, *, dir_fd=None):
            if (path == self.checksum.name and dir_fd is not None
                    and os.path.samestat(os.fstat(dir_fd), generation_status)):
                try:
                    unlink(self.archive.name, dir_fd=dir_fd)
                except FileNotFoundError:
                    pass
                raise PermissionError("fixture removal failed after unlink")
            return unlink(path, dir_fd=dir_fd)

        warning = io.StringIO()
        with (
            patch.object(distribution.time, "time", return_value=grace_end),
            patch.object(os, "unlink", partial),
            contextlib.redirect_stderr(warning),
        ):
            distribution.publish_archive(third, self.archive)
        self.assertIn("fixture removal failed after unlink", warning.getvalue())
        self.assertFalse(pinned.parent.exists())
        self.assertFalse(marker.exists())
        (pending,) = store.glob(prefix + "*")
        self.assertFalse((pending / self.archive.name).exists())
        self.assertTrue((pending / self.checksum.name).is_file())
        self.check_pair(previous, b"new archive")
        self.check_pair(self.archive, b"third archive")

        distribution.publish_archive(self.old, self.archive)

        self.assertFalse(pending.exists())
        self.assertEqual(self.archive.resolve(strict=True), pinned)
        self.check_pair(self.archive, b"old archive")
        self.check_pair(store / "previous" / self.archive.name, b"third archive")

    def test_prune_preserves_files_added_during_collection(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        rename, listdir = Path.rename, os.listdir
        for timing in ("before-parking", "after-listing"):
            with self.subTest(timing=timing):
                folder = self.root.resolve() / timing
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                generation = pinned.parent
                store = generation.parent
                prefix = ".pruning-" + generation.name + "-"
                (generation / ".DS_Store").write_bytes(b"Finder metadata")
                generation_status = generation.stat()
                distribution.publish_archive(self.new, archive)
                distribution.publish_archive(third, archive)
                marker = distribution.retirement_marker(store, generation.name)
                after_grace = marker.stat().st_mtime + distribution.GENERATION_GRACE + 1

                def write_before_parking(path, destination, generation=generation, timing=timing):
                    if timing == "before-parking" and path == generation:
                        (path / "notes.txt").write_text("keep")
                    return rename(path, destination)

                def write_after_listing(path, store=store, prefix=prefix, timing=timing,
                                        generation_status=generation_status):
                    entries = listdir(path)
                    if (timing == "after-listing" and isinstance(path, int)
                            and os.path.samestat(os.fstat(path), generation_status)):
                        (parked,) = store.glob(prefix + "*")
                        (parked / "notes.txt").write_text("keep")
                    return entries

                warning = io.StringIO()
                with (
                    patch.object(distribution.time, "time", return_value=after_grace),
                    patch.object(Path, "rename", write_before_parking),
                    patch.object(os, "listdir", write_after_listing),
                    contextlib.redirect_stderr(warning),
                ):
                    distribution.publish_archive(third, archive)
                parked_dirs = list(store.glob(prefix + "*"))
                self.assertEqual(len(parked_dirs), 1, "Expected the parked directory to retain notes.txt")
                parked = parked_dirs[0]
                self.assertFalse(generation.exists())
                self.assertEqual((parked / "notes.txt").read_text(), "keep")
                self.assertIn(str(parked), warning.getvalue())
                if timing == "before-parking":
                    self.check_pair(parked / archive.name, b"old archive")

                warning = io.StringIO()
                with contextlib.redirect_stderr(warning):
                    distribution.publish_archive(third, archive)
                self.assertEqual((parked / "notes.txt").read_text(), "keep")
                self.assertIn(str(parked), warning.getvalue())
                self.assertIn("notes.txt", warning.getvalue())
                self.check_pair(archive, b"third archive")
                self.check_pair(store / "previous" / archive.name, b"new archive")

    def test_prune_preserves_nonregular_entries_in_parked_generations(self):
        distribution.publish_archive(self.old, self.archive)
        store = self.archive.resolve(strict=True).parent.parent
        legacy = store / (".pruning-" + "a" * 64)
        parked = store / (".pruning-" + "b" * 64 + "-" + "c" * 32)
        legacy.mkdir()
        parked.mkdir()
        archive_alias = legacy / self.archive.name
        archive_alias.symlink_to(self.old)
        checksum_directory = parked / self.checksum.name
        checksum_directory.mkdir()
        (checksum_directory / "notes.txt").write_text("keep")
        (parked / self.archive.name).write_bytes(b"partial generation")

        warning = io.StringIO()
        with contextlib.redirect_stderr(warning):
            distribution.publish_archive(self.new, self.archive)
        self.assertEqual(archive_alias.resolve(strict=True), self.old.resolve())
        self.assertEqual((checksum_directory / "notes.txt").read_text(), "keep")
        self.assertEqual((parked / self.archive.name).read_bytes(), b"partial generation")
        self.assertIn(legacy.name, warning.getvalue())
        self.assertIn(parked.name, warning.getvalue())
        self.check_pair(self.archive, b"new archive")

    def test_prune_does_not_follow_replacement_symlink(self):
        root = self.root.resolve()
        archive = root / self.archive.name
        distribution.publish_archive(self.old, archive)
        store = archive.resolve(strict=True).parent.parent
        parked = store / (".pruning-" + "a" * 64)
        parked.mkdir()
        moved = root / "moved"
        outside = root / "outside"
        outside.mkdir()
        unrelated = outside / archive.name
        unrelated.write_text("keep")
        open_path = os.open

        def replace_before_open(path, *args, **kwargs):
            if path == parked:
                parked.rename(moved)
                parked.symlink_to(outside, target_is_directory=True)
            return open_path(path, *args, **kwargs)

        warning = io.StringIO()
        with patch.object(os, "open", replace_before_open), contextlib.redirect_stderr(warning):
            distribution.publish_archive(self.new, archive)
        self.assertTrue(parked.is_symlink())
        self.assertEqual(unrelated.read_text(), "keep")
        self.assertIn(str(parked), warning.getvalue())
        self.check_pair(archive, b"new archive")

    def test_legacy_prune_slot_cannot_block_an_expired_generation(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        for kind in ("file", "symlink", "directory"):
            with self.subTest(kind=kind):
                folder = self.root / kind
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                store = pinned.parent.parent
                distribution.publish_archive(self.new, archive)
                previous = archive.resolve(strict=True)
                distribution.publish_archive(third, archive)
                marker = distribution.retirement_marker(store, pinned.parent.name)
                prune_slot = store / (".pruning-" + pinned.parent.name)
                if kind == "file":
                    prune_slot.write_text("keep")
                elif kind == "symlink":
                    prune_slot.symlink_to(previous)
                else:
                    prune_slot.mkdir()
                    (prune_slot / self.checksum.name).write_text("legacy partial deletion")
                def prune_slot_last(path, store=store, slot_name=prune_slot.name, iterdir=Path.iterdir):
                    entries = iterdir(path)
                    if path.resolve() == store:
                        return iter(sorted(entries, key=lambda item: item.name == slot_name))
                    return entries

                after_grace = marker.stat().st_mtime + distribution.GENERATION_GRACE + 1
                with (
                    patch.object(distribution.time, "time", return_value=after_grace),
                    patch.object(Path, "iterdir", prune_slot_last),
                ):
                    distribution.publish_archive(third, archive)
                self.assertFalse(pinned.parent.exists())
                self.assertFalse(marker.exists())
                self.check_pair(previous, b"new archive")
                self.check_pair(archive, b"third archive")
                if kind == "file":
                    self.assertEqual(prune_slot.read_text(), "keep")
                elif kind == "symlink":
                    self.assertTrue(prune_slot.is_symlink())
                    self.assertEqual(prune_slot.resolve(strict=True), previous)
                else:
                    self.assertFalse(prune_slot.exists())

    def test_republication_repairs_legacy_partial_generations(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        for missing in ("archive", "checksum", "both"):
            with self.subTest(missing=missing):
                folder = self.root / missing
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                checksum = pinned.with_name(self.checksum.name)
                store = pinned.parent.parent
                distribution.publish_archive(self.new, archive)
                distribution.publish_archive(third, archive)
                distribution.retirement_marker(store, pinned.parent.name).unlink()
                if missing != "checksum":
                    pinned.unlink()
                if missing != "archive":
                    checksum.unlink()
                survivors = {path: path.stat().st_ino for path in pinned.parent.iterdir()}

                distribution.publish_archive(self.old, archive)

                self.assertEqual(archive.resolve(strict=True), pinned)
                self.check_pair(archive, b"old archive")
                self.check_pair(store / "previous" / archive.name, b"third archive")
                for path, inode in survivors.items():
                    self.assertEqual(path.stat().st_ino, inode)

    def test_repair_rejects_a_member_created_at_installation(self):
        def with_competing_writer(install, member):
            def install_member(source, destination):
                if destination == member:
                    member.write_bytes(b"concurrent member")
                return install(source, destination)
            return install_member

        for missing_archive in (True, False):
            with self.subTest(missing_archive=missing_archive):
                folder = self.root.resolve() / str(missing_archive)
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                checksum = pinned.with_name(self.checksum.name)
                missing, survivor = (pinned, checksum) if missing_archive else (checksum, pinned)
                survivor_inode = survivor.stat().st_ino
                store = pinned.parent.parent
                distribution.publish_archive(self.new, archive)
                pointers = tuple(os.readlink(store / name) for name in ("current", "previous"))
                missing.unlink()

                with (
                    patch.object(os, "link", side_effect=with_competing_writer(os.link, missing)),
                    patch.object(os, "rename", side_effect=with_competing_writer(os.rename, missing)),
                    self.assertRaisesRegex(FileExistsError, "Archive generation member appeared") as error,
                ):
                    distribution.publish_archive(self.old, archive)
                self.assertEqual(error.exception.filename, str(missing))
                self.assertEqual(tuple(os.readlink(store / name) for name in ("current", "previous")),
                                 pointers)
                self.check_pair(archive, b"new archive")
                self.assertEqual(missing.read_bytes(), b"concurrent member")
                self.assertEqual(survivor.stat().st_ino, survivor_inode)

    def test_repair_reports_hard_link_errors_with_destination(self):
        archive = self.root.resolve() / self.archive.name
        distribution.publish_archive(self.old, archive)
        pinned = archive.resolve(strict=True)
        checksum = pinned.with_name(self.checksum.name)
        checksum_inode = checksum.stat().st_ino
        distribution.publish_archive(self.new, archive)
        pinned.unlink()
        for code in (errno.ENOTSUP, errno.EPERM, errno.ENOSYS, errno.EIO):
            with self.subTest(code=code):
                original = OSError(code, os.strerror(code))
                with (
                    patch.object(os, "link", side_effect=original),
                    self.assertRaisesRegex(OSError, "Could not install archive generation member by hard link") as error,
                ):
                    distribution.publish_archive(self.old, archive)
                self.assertEqual(error.exception.errno, code)
                self.assertEqual(error.exception.filename, str(pinned))
                self.assertIn(os.strerror(code), str(error.exception))
                self.assertIs(error.exception.__cause__, original)
                self.check_pair(archive, b"new archive")
                self.assertFalse(pinned.exists())
                self.assertEqual(checksum.stat().st_ino, checksum_inode)

    def test_republication_accepts_finder_metadata_only_on_a_verified_pair(self):
        for kind in ("complete", "partial", "bad-checksum", "symlink", "directory", "appledouble"):
            with self.subTest(kind=kind):
                folder = self.root / kind
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                metadata = pinned.parent / ".DS_Store"
                checksum = pinned.with_name(self.checksum.name)
                distribution.publish_archive(self.new, archive)
                if kind == "symlink":
                    metadata.symlink_to(self.old)
                elif kind == "directory":
                    metadata.mkdir()
                elif kind == "appledouble":
                    metadata.write_bytes(b"finder metadata")
                    metadata.with_name("._.DS_Store").write_bytes(b"AppleDouble file")
                else:
                    metadata.write_bytes(b"finder metadata")
                if kind == "partial":
                    pinned.unlink()
                elif kind == "bad-checksum":
                    checksum.write_text("0" * 64 + "  " + pinned.name + "\n")

                if kind == "complete":
                    distribution.publish_archive(self.old, archive)
                    self.assertEqual(archive.resolve(strict=True), pinned)
                    self.check_pair(archive, b"old archive")
                    self.assertEqual(metadata.read_bytes(), b"finder metadata")
                else:
                    with self.assertRaisesRegex(ValueError, "Invalid stored archive generation"):
                        distribution.publish_archive(self.old, archive)
                    self.check_pair(archive, b"new archive")

    def test_republication_tolerates_finder_metadata_disappearing_after_listing(self):
        archive = self.root.resolve() / self.archive.name
        distribution.publish_archive(self.old, archive)
        pinned = archive.resolve(strict=True)
        distribution.publish_archive(self.new, archive)
        metadata = pinned.parent / ".DS_Store"
        metadata.write_bytes(b"finder metadata")
        lstat = Path.lstat

        def lstat_after_finder_removal(path):
            if path == metadata:
                metadata.unlink()
            return lstat(path)

        with patch.object(Path, "lstat", lstat_after_finder_removal):
            distribution.publish_archive(self.old, archive)
        self.assertFalse(metadata.exists())
        self.assertEqual(archive.resolve(strict=True), pinned)
        self.check_pair(archive, b"old archive")

    def test_republication_reports_generation_moved_during_inspection(self):
        root = self.root.resolve()
        archive = root / self.archive.name
        third = root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, archive)
        pinned = archive.resolve(strict=True)
        generation = pinned.parent
        store = generation.parent
        metadata = generation / ".DS_Store"
        metadata.write_bytes(b"finder metadata")
        distribution.publish_archive(self.new, archive)
        distribution.publish_archive(third, archive)
        moved = root / "moved"
        lstat = Path.lstat

        def move_generation(path):
            if path == metadata:
                generation.rename(moved)
            return lstat(path)

        with (
            patch.object(Path, "lstat", move_generation),
            self.assertRaisesRegex(FileNotFoundError, "Archive generation changed during inspection.*Retry publication")
            as error,
        ):
            distribution.publish_archive(self.old, archive)
        self.assertEqual(error.exception.filename, str(generation))
        self.assertEqual(error.exception.errno, errno.ENOENT)
        self.check_pair(archive, b"third archive")
        self.check_pair(store / "previous" / archive.name, b"new archive")
        self.check_pair(moved / pinned.name, b"old archive")

        distribution.publish_archive(self.old, archive)
        self.assertEqual(archive.resolve(strict=True), pinned)
        self.check_pair(archive, b"old archive")
        self.check_pair(moved / pinned.name, b"old archive")

    def test_pruning_accepts_only_regular_finder_metadata(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        grace = distribution.GENERATION_GRACE
        for kind in ("regular", "symlink", "directory"):
            with self.subTest(kind=kind):
                folder = self.root / kind
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                metadata = pinned.parent / ".DS_Store"
                if kind == "regular":
                    metadata.write_bytes(b"finder metadata")
                elif kind == "symlink":
                    metadata.symlink_to(self.old)
                else:
                    metadata.mkdir()
                distribution.publish_archive(self.new, archive)
                now = int(pinned.parent.stat().st_mtime) + 60
                with patch.object(distribution.time, "time", return_value=now):
                    distribution.publish_archive(third, archive)
                with patch.object(distribution.time, "time", return_value=now + grace - 1):
                    distribution.publish_archive(third, archive)
                self.check_pair(pinned, b"old archive")
                with patch.object(distribution.time, "time", return_value=now + grace + 1):
                    distribution.publish_archive(third, archive)
                if kind == "regular":
                    self.assertFalse(pinned.parent.exists())
                else:
                    self.check_pair(pinned, b"old archive")
                self.check_pair(archive, b"third archive")
                self.check_pair(pinned.parent.parent / "previous" / archive.name, b"new archive")

    def test_republication_rejects_invalid_surviving_generation_members(self):
        for kind in ("archive", "checksum", "extra", "symlink", "generation-symlink"):
            with self.subTest(kind=kind):
                folder = self.root / kind
                folder.mkdir()
                archive = folder / self.archive.name
                distribution.publish_archive(self.old, archive)
                pinned = archive.resolve(strict=True)
                checksum = pinned.with_name(self.checksum.name)
                distribution.publish_archive(self.new, archive)
                if kind == "archive":
                    checksum.unlink()
                    pinned.write_bytes(b"wrong archive")
                elif kind == "checksum":
                    pinned.unlink()
                    checksum.write_text("wrong checksum")
                elif kind == "extra":
                    pinned.unlink()
                    (pinned.parent / "stray").write_text("keep")
                elif kind == "symlink":
                    checksum.unlink()
                    pinned.unlink()
                    pinned.symlink_to(self.old)
                else:
                    outside = folder / "outside"
                    pinned.parent.rename(outside)
                    pinned.parent.symlink_to(outside, target_is_directory=True)

                with self.assertRaisesRegex(ValueError, "Invalid stored archive generation"):
                    distribution.publish_archive(self.old, archive)

                self.check_pair(archive, b"new archive")
                if kind in ("extra", "checksum"):
                    self.assertFalse(pinned.exists())
                if kind in ("archive", "symlink"):
                    self.assertFalse(checksum.exists())

    def test_republication_retry_syncs_repaired_generation_before_switching(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        distribution.publish_archive(self.new, self.archive)
        distribution.publish_archive(third, self.archive)
        pinned.unlink()
        sync_path = distribution.sync_path

        def fail_repaired_directory(path):
            if path.resolve() == pinned.parent:
                raise OSError("fixture repaired generation sync failed")
            sync_path(path)

        with patch.object(distribution, "sync_path", side_effect=fail_repaired_directory):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, "fixture repaired generation sync failed"):
                    distribution.publish_archive(self.old, self.archive)
                self.check_pair(pinned, b"old archive")
                self.check_pair(self.archive, b"third archive")

        distribution.publish_archive(self.old, self.archive)
        self.check_pair(self.archive, b"old archive")

    def test_install_retry_syncs_store_before_switching_equal_pointers(self):
        third = self.root / "third"
        third.write_bytes(b"third archive")
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        store = pinned.parent.parent
        replace_link = distribution.replace_link

        def interrupt_current(scratch, destination, target):
            if destination.name == "current":
                raise OSError("fixture interrupted before pointer switch")
            replace_link(scratch, destination, target)

        with patch.object(distribution, "replace_link", side_effect=interrupt_current):
            with self.assertRaisesRegex(OSError, "fixture interrupted before pointer switch"):
                distribution.publish_archive(self.new, self.archive)
        self.assertEqual(os.readlink(store / "current"), pinned.parent.name)
        self.assertEqual(os.readlink(store / "previous"), pinned.parent.name)

        incoming = store / file_hash(third) / self.archive.name
        sync_path = distribution.sync_path

        def fail_store_sync(path):
            if path.resolve() == store:
                raise OSError("fixture store sync failed")
            sync_path(path)

        with patch.object(distribution, "sync_path", side_effect=fail_store_sync):
            for _ in range(2):
                with self.assertRaisesRegex(OSError, "fixture store sync failed"):
                    distribution.publish_archive(third, self.archive)
                self.check_pair(incoming, b"third archive")
                self.assertEqual(os.readlink(store / "current"), pinned.parent.name)
                self.assertEqual(os.readlink(store / "previous"), pinned.parent.name)
                self.check_pair(self.archive, b"old archive")

        distribution.publish_archive(third, self.archive)
        self.assertEqual(self.archive.resolve(strict=True), incoming)
        self.assertEqual(os.readlink(store / "previous"), pinned.parent.name)
        self.check_pair(self.archive, b"third archive")

    def test_legacy_mismatch_is_preserved(self):
        self.archive.write_bytes(b"legacy")
        self.checksum.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            distribution.publish_archive(self.new, self.archive)
        self.assertEqual(self.archive.read_bytes(), b"legacy")
        self.assertEqual(self.checksum.read_bytes(), b"bad")

    def test_process_death_while_adopting_flat_pair_can_be_retried(self):
        self.archive.write_bytes(self.old.read_bytes())
        self.checksum.write_text(file_hash(self.old) + "  " + self.archive.name + "\n")
        script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tiger_distribution as distribution
archive = Path(sys.argv[3])
replace = os.replace
def interrupt(source, target):
    replace(source, target)
    if Path(target) == archive:
        os._exit(71)
distribution.os.replace = interrupt
distribution.publish_archive(Path(sys.argv[2]), archive)
"""
        child = subprocess.run([sys.executable, "-c", script, str(SCRIPTS), str(self.new),
                                str(self.archive)], timeout=10, check=False)
        self.assertEqual(child.returncode, 71)
        self.check_pair(self.archive, b"old archive")
        pinned = self.archive.resolve(strict=True)
        distribution.publish_archive(self.new, self.archive)
        self.check_pair(pinned, b"old archive")
        self.check_pair(self.archive.resolve(strict=True), b"new archive")

    def test_process_exit_before_and_after_switch_preserves_selected_pair(self):
        script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import tiger_distribution as distribution
replace = os.replace
def interrupt(source, target):
    if Path(target).name == "current" and sys.argv[4] == "before":
        os._exit(71)
    replace(source, target)
    if Path(target).name == "current" and sys.argv[4] == "after":
        os._exit(72)
distribution.os.replace = interrupt
distribution.publish_archive(Path(sys.argv[2]), Path(sys.argv[3]))
"""
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        for point, code, content in (("before", 71, b"old archive"), ("after", 72, b"new archive")):
            with self.subTest(point=point):
                child = subprocess.run([sys.executable, "-c", script, str(SCRIPTS), str(self.new),
                                        str(self.archive), point], timeout=10, check=False)
                self.assertEqual(child.returncode, code)
                self.check_pair(self.archive.resolve(strict=True), content)
                self.check_pair(pinned, b"old archive")

    def test_overlapping_writers_publish_complete_generations_for_pinned_readers(self):
        distribution.publish_archive(self.old, self.archive)
        pinned = self.archive.resolve(strict=True)
        first_entered, release, second_entered = threading.Event(), threading.Event(), threading.Event()
        third = self.root / "third"
        third.write_bytes(b"third archive")
        store_generation = distribution.store_generation

        def observing_store(source, *args):
            if source == self.new:
                first_entered.set()
                if not release.wait(5):
                    raise RuntimeError("writer did not resume")
            return store_generation(source, *args)

        def second():
            second_entered.set()
            distribution.publish_archive(third, self.archive)

        with patch.object(distribution, "store_generation", side_effect=observing_store), ThreadPoolExecutor(2) as pool:
            first = pool.submit(distribution.publish_archive, self.new, self.archive)
            try:
                self.assertTrue(first_entered.wait(5))
                later = pool.submit(second)
                self.assertTrue(second_entered.wait(5))
                self.check_pair(self.archive.resolve(strict=True), b"old archive")
            finally:
                release.set()
            first.result(timeout=5)
            later.result(timeout=5)
        self.check_pair(pinned, b"old archive")
        self.check_pair(self.archive, b"third archive")
        self.check_pair(pinned.parent.parent / file_hash(self.new) / self.archive.name, b"new archive")


class TigerPackagingCommand(DistributionFixture):
    def test_worktree_dependencies_are_explicit_and_external_files_mounted_readonly(self):
        extra = self.write("external/notice, with spaces.txt", "additional notice")
        calls = []
        with (
            patch.object(tiger, "ROOT", self.root),
            patch.object(
                tiger.subprocess, "run", side_effect=lambda argv, **kw: calls.append(argv)
            ),
            patch.object(
                sys,
                "argv",
                [
                    "tiger",
                    "package-portable",
                    "--ca-bundle",
                    str(self.ca),
                    "--extra-license",
                    str(extra),
                ],
            ),
        ):
            tiger.main()
        self.assertEqual(len(calls), 2)
        command = calls[1]
        mounts = {}
        for i, arg in enumerate(command):
            if arg == "--mount":
                fields = next(csv.reader([command[i + 1]]))
                values = dict(x.split("=", 1) for x in fields if "=" in x)
                mounts[values["dst"]] = (values["src"], "readonly" in fields)
        self.assertEqual(mounts["/codet-deps"], (str(self.deps.resolve()), True))
        self.assertEqual(mounts["/project"], (str(self.root), True))
        self.assertEqual(mounts["/run/codet-packaging/ca.pem"], (str(self.ca.resolve()), True))
        self.assertEqual(command[command.index("--network") + 1], "none")
        self.assertEqual(command[command.index("--entrypoint") + 2], "sha256:" + "d" * 64)

    def test_bad_paths_notices_and_ca_fail_before_docker(self):
        missing = self.root / "missing.pem"
        loop = self.root / "loop"
        loop.symlink_to(loop)
        for path in (missing, loop, self.root):
            with (
                self.subTest(path=path),
                patch.object(tiger, "ROOT", self.root),
                patch.object(tiger, "docker") as docker,
                patch.object(sys, "argv", ["tiger", "package-portable", "--ca-bundle", str(path)]),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    tiger.main()
                docker.assert_not_called()
        collision = self.write("extra/gcc-GPL-3.0.txt", "collision")
        with (
            patch.object(tiger, "ROOT", self.root),
            patch.object(tiger, "docker") as docker,
            patch.object(
                sys,
                "argv",
                [
                    "tiger",
                    "package-portable",
                    "--ca-bundle",
                    str(self.ca),
                    "--extra-license",
                    str(collision),
                ],
            ),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit):
                tiger.main()
            docker.assert_not_called()


class TigerBuildProvenance(DistributionFixture):
    def prepare(self):
        with patch.object(provenance.subprocess, "check_output", side_effect=self.git):
            return provenance.prepare(self.root, self.deps, "sha256:" + "d" * 64)

    def test_changed_sources_and_documents_are_rejected_before_configure(self):
        for name in ("src/modern/fixture.cpp", "docs/MODERN-AGENT.md"):
            with self.subTest(name=name):
                folder = self.prepare()
                path = self.root / name
                before = path.read_bytes()
                path.write_bytes(b"changed")
                try:
                    with (
                        patch.object(provenance, "run") as run,
                        self.assertRaisesRegex(ValueError, "changed before configure"),
                    ):
                        provenance.build(self.root, folder)
                    run.assert_not_called()
                finally:
                    path.write_bytes(before)

    def test_failed_build_cannot_replace_the_previously_verified_build(self):
        folder = self.prepare()
        previous = (self.root / "build/tiger-current.json").read_bytes()

        def compiler(path):
            return dict(path=str(path), sha256="b" * 64, version="fixture")

        with (
            patch.object(provenance, "compiler", side_effect=compiler),
            patch.object(
                provenance, "run", side_effect=subprocess.CalledProcessError(1, ["cmake"])
            ) as run,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                provenance.build(self.root, folder)
            self.assertEqual(run.call_args.kwargs["timeout"], 600)
        self.assertEqual(json.loads((folder / "provenance.json").read_text())["status"], "failed")
        self.assertEqual((self.root / "build/tiger-current.json").read_bytes(), previous)
        self.assertEqual(provenance.load(self.root)[0], self.folder)

    def test_successful_mock_build_binds_compilers_and_detects_during_build_changes(self):
        for mutate in (False, True):
            with self.subTest(mutate=mutate):
                folder = self.prepare()
                source = self.root / "src/modern/fixture.cpp"
                before = source.read_bytes()

                def compiler(path):
                    return dict(path=str(path), sha256="b" * 64, version="fixture")

                def run(argv, folder=folder, mutate=mutate, source=source, **kwargs):
                    output = folder / "native"
                    if "-S" in argv:
                        output.mkdir()
                        (output / "CMakeCache.txt").write_text(
                            "CMAKE_HOME_DIRECTORY:INTERNAL="
                            + str(self.root)
                            + "\n"
                        )
                        for name in ("compile_commands.json", "Makefile"):
                            (output / name).write_text("configured")
                        (output / "codet-compiler-identity.json").write_text(json.dumps(dict(
                            format=1, source=str(self.root), binary=str(output),
                            generator="Unix Makefiles", build_type="Release", compilers={
                                lang:dict(path="/usr/local/bin/powerpc-apple-darwin8-"+name,
                                          id="GNU", version="14.2.0")
                                for lang,name in (("C","gcc"),("CXX","g++"))})))
                    else:
                        for name in provenance.BINARIES:
                            (output / name).write_bytes(b"new binary")
                        if mutate:
                            source.write_bytes(b"changed during build")
                    return subprocess.CompletedProcess(argv, 0)

                try:
                    with (
                        patch.object(provenance, "compiler", side_effect=compiler),
                        patch.object(provenance, "run", side_effect=run),
                    ):
                        if mutate:
                            with self.assertRaisesRegex(ValueError, "changed during build"):
                                provenance.build(self.root, folder)
                            self.assertEqual(
                                json.loads((folder / "provenance.json").read_text())["status"],
                                "failed",
                            )
                        else:
                            provenance.build(self.root, folder)
                            record = json.loads((folder / "provenance.json").read_text())
                            self.assertEqual(record["before"], record["after"])
                            self.assertEqual(record["status"], "built")
                            self.assertEqual(set(record["outputs"]), set(provenance.BINARIES))
                finally:
                    source.write_bytes(before)

    def test_modified_cache_and_incomplete_metadata_cannot_be_packaged(self):
        cache = self.folder / "native/CMakeCache.txt"
        cache.write_text("different compiler")
        with self.assertRaisesRegex(ValueError, "configuration changed"):
            provenance.load(self.root)
        cache.write_text("CMakeCache.txt frozen")
        record = json.loads((self.folder / "provenance.json").read_text())
        record["compilers"] = {}
        atomic_json(self.folder / "provenance.json", record)
        atomic_json(
            self.root / "build/tiger-current.json",
            dict(build_id=self.folder.name, sha256=file_hash(self.folder / "provenance.json")),
        )
        with self.assertRaisesRegex(ValueError, "Incomplete Tiger configuration"):
            provenance.load(self.root)

    def test_worktree_mounts_resolve_external_dependencies_without_container_git(self):
        with tempfile.TemporaryDirectory() as external:
            target = Path(external) / "dependencies"
            self.deps.rename(target)
            self.deps.symlink_to(target, target_is_directory=True)
            self.write(".git", "gitdir: /outside/worktree/metadata")
            calls = []
            with (
                patch.object(tiger, "ROOT", self.root),
                patch.object(
                    tiger.subprocess, "run", side_effect=lambda argv, **kw: calls.append(argv)
                ),
                patch.object(
                    sys, "argv", ["tiger", "package-portable", "--ca-bundle", str(self.ca)]
                ),
            ):
                tiger.main()
            command = calls[-1]
            self.assertIn(tiger.bind_mount(target.resolve(), "/codet-deps", True), command)
            self.assertFalse(any("git" == token for token in command))

    def test_missing_legacy_provenance_is_an_identifying_error(self):
        (self.root / "build/tiger-current.json").unlink()
        with self.assertRaisesRegex(ValueError, "source-bound Tiger build"):
            provenance.load(self.root)


class MachOInspection(unittest.TestCase):
    def test_cached_linkage_is_invalidated_after_rewriting(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "binary"
            path.write_bytes(b"fixture")
            calls = []

            def output(*argv):
                calls.append(argv)
                return (
                    "binary:\n/first/lib.dylib\n"
                    if len(calls) == 1
                    else "binary:\n/second/lib.dylib\n"
                )

            inspection = MachO(output, "tool-")
            self.assertEqual(inspection.dependencies(path), ["/first/lib.dylib"])
            self.assertEqual(inspection.dependencies(path), ["/first/lib.dylib"])
            self.assertEqual(len(calls), 1)
            inspection.invalidate(path)
            self.assertEqual(inspection.dependencies(path), ["/second/lib.dylib"])
            self.assertEqual(len(calls), 2)


class TLSFixtureReliability(unittest.TestCase):
    def test_stalled_handshake_does_not_block_other_connections(self):
        with tempfile.TemporaryDirectory() as temporary, tls_server(Path(temporary)) as server:
            with socket.create_connection(server.server_address, timeout=3):
                context = ssl.create_default_context(cafile=str(server.certificate))
                request = urllib.request.Request(
                    "https://127.0.0.1:" + str(server.server_port) + "/v1/chat/completions",
                    data=b"{}",
                )
                with urllib.request.urlopen(request, context=context, timeout=3) as response:
                    self.assertIn(b"trusted TLS fixture", response.read())
                self.assertEqual(server.requests, ["/v1/chat/completions"])

    def test_cleanup_cannot_replace_original_failure(self):
        original = ValueError("primary fixture failure")
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaises(ValueError) as caught:
                with tls_server(Path(temporary)) as server:
                    close = server.server_close

                    def failing_close():
                        close()
                        raise RuntimeError("secondary close failure")

                    server.server_close = failing_close
                    raise original
            self.assertIs(caught.exception, original)


class TigerLauncher(DistributionFixture):
    def test_external_symlink_preserves_working_directory_and_explicit_terminal_data(self):
        self.package()
        extract = self.root / "extracted"
        extract.mkdir()
        with tarfile.open(self.archive) as archive:
            for item in archive:
                if item.isfile():
                    target = extract / item.name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(archive.extractfile(item).read())
                    target.chmod(item.mode)
        binary = extract / "codet-tiger/bin/codet"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$TERMINFO" "$CODET_CA_BUNDLE"\n')
        binary.chmod(0o755)
        link = self.root / "external launcher"
        link.symlink_to(extract / "codet-tiger/codet")
        env = dict(os.environ, TERMINFO="/chosen/terminfo", CODET_CA_BUNDLE="/chosen/runtime.pem")
        result = subprocess.run(
            [str(link)],
            cwd=self.root,
            text=True,
            capture_output=True,
            env=env,
            timeout=5,
            check=True,
        )
        self.assertEqual(
            result.stdout.splitlines(),
            [str(self.root.resolve()), "/chosen/terminfo", "/chosen/runtime.pem"],
        )


class TigerAcceptancePrerequisites(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Uses Darwin time -l; host fixture only")
    def test_stock_system_without_otool_still_records_acceptance_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bundle = root / "bundle"
            bundle.mkdir()
            commands = root / "commands"
            commands.mkdir()
            shutil.copyfile(SCRIPTS / "tiger-acceptance.sh", bundle / "tiger-acceptance.sh")
            for name in ("dirname", "mkdir", "mktemp", "uname", "rm"):
                (commands / name).symlink_to(shutil.which(name))
            for name in ("codet", "codet_tests", "codet_persistence_bench"):
                executable = bundle / name
                executable.write_text("#!/bin/sh\nexit 0\n")
                executable.chmod(0o755)
            report = root / "reports"
            result = subprocess.run(
                ["/bin/sh", str(bundle / "tiger-acceptance.sh")],
                cwd=root,
                env=dict(os.environ, PATH=str(commands), CODET_ACCEPTANCE_REPORT=str(report)),
                text=True,
                capture_output=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("otool is not installed", (report / "dependencies.txt").read_text())
            self.assertTrue((report / "tests.txt").exists())


class OpenSSLPrerequisite(unittest.TestCase):
    def test_configured_absolute_executable_generates_certificates_without_path(self):
        executable = openssl_executable()
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, PATH=temporary, CODET_TEST_OPENSSL=executable),
        ):
            certificate, key = create_certificate(Path(temporary))
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certificate, key)

    def test_missing_executable_has_clear_execution_time_error(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(os.environ, PATH=temporary, CODET_TEST_OPENSSL=""),
        ):
            with self.assertRaisesRegex(RuntimeError, "Host TLS tests require"):
                openssl_executable()


if __name__ == "__main__":
    unittest.main()
