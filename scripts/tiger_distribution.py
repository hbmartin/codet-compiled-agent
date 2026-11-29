"""Shared fail-closed inputs and deterministic archives for Tiger distributions."""

import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import ssl
import stat
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from dependency_paths import dependency_root
from verified_sources import file_hash

CPP_NOTICES = (
    ("googletest", "LICENSE"),
    ("json", "LICENSE.MIT"),
    ("tomlplusplus", "LICENSE"),
    ("json-schema-validator", "LICENSE"),
)
RUNTIME_NOTICES = (
    ("legacy-support", "LICENSE"),
    ("zlib", "LICENSE"),
    ("openssl", "LICENSE.txt"),
    ("curl", "COPYING"),
    ("ncurses", "COPYING"),
    ("libedit", "COPYING"),
)
DOCUMENTS = (
    "PROMPTS.md",
    "TIGER-ACCEPTANCE.md",
    "MODERN-AGENT.md",
    "CODEX-TOOLS.md",
    "RELIABILITY-MODERNIZATION.md",
    "FEATURE-PORT.md",
    "REVIEW-FOLLOWUP.md",
)


def required_bytes(path):
    try:
        data = path.read_bytes()
    except OSError as error:
        raise ValueError("Cannot read required distribution input: " + str(path)) from error
    if not data.strip():
        raise ValueError("Empty required distribution input: " + str(path))
    return data


def required_notices(root, deps=None):
    deps = deps or dependency_root(root)
    result = {
        name + ".txt": required_bytes(deps / name / relative) for name, relative in CPP_NOTICES
    }
    result.update(
        {
            name + "-" + relative: required_bytes(deps / ("tiger-" + name) / relative)
            for name, relative in RUNTIME_NOTICES
        }
    )
    header = required_bytes(deps / "tiger-sqlite/sqlite3.h")[:65536].lstrip()
    end = header.find(b"*/")
    if (
        not header.startswith(b"/*")
        or end < 0
        or b"The author disclaims copyright" not in header[:end]
    ):
        raise ValueError(
            "Missing SQLite copyright disclaimer: " + str(deps / "tiger-sqlite/sqlite3.h")
        )
    notice = re.split(rb"\n\*{20,}", header[:end], maxsplit=1)[0].rstrip()
    result["sqlite-NOTICE.txt"] = notice + b"\n*/\n"
    registry = json.loads(required_bytes(root / "licenses/distribution-notices.json"))
    expected = {"gcc-GPL-3.0.txt", "gcc-Runtime-Library-Exception-3.1.txt", "mozilla-MPL-2.0.txt"}
    if registry.get("format") != 1 or set(registry.get("notices", {})) != expected:
        raise ValueError("Incomplete distribution license registry")
    for name, identity in registry["notices"].items():
        data = required_bytes(root / "licenses" / name)
        if hashlib.sha256(data).hexdigest() != identity["sha256"]:
            raise ValueError("Distribution license digest mismatch: " + name)
        result[name] = data
    return result


def distribution_inputs(root, deps=None):
    result = {name: required_bytes(root / "docs" / name) for name in DOCUMENTS}
    for name in ("LICENSE.md", "dependencies.lock.json", "tiger-dependencies.lock.json"):
        result[name] = required_bytes(root / name)
    result["tiger-acceptance.sh"] = required_bytes(root / "scripts/tiger-acceptance.sh")
    result["tests/fixtures/events-v1.jsonl"] = required_bytes(
        root / "tests/fixtures/events-v1.jsonl"
    )
    for path in sorted((root / "licenses").rglob("*")):
        if path.is_file():
            result[path.relative_to(root).as_posix()] = required_bytes(path)
    for name, data in required_notices(root, deps).items():
        key = "licenses/" + name
        if key in result and result[key] != data:
            raise ValueError("License basename collision: " + name)
        result[key] = data
    return result


def validate_ca(root, certificate, identity=None, with_bytes=False):
    identity = (
        identity or json.loads((root / "tiger-dependencies.lock.json").read_text())["ca_bundle"]
    )
    data = required_bytes(certificate)
    if hashlib.sha256(data).hexdigest() != identity["sha256"]:
        raise ValueError("CA bundle must match the pinned Mozilla digest: " + str(certificate))
    certificates = re.findall(
        rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", data, re.S
    )
    if not certificates or data.count(b"-----BEGIN CERTIFICATE-----") != len(certificates):
        raise ValueError("Malformed Mozilla PEM certificate bundle")
    for number, pem in enumerate(certificates):
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.load_verify_locations(cadata=pem.decode("ascii"))
        except (ValueError, UnicodeError, ssl.SSLError) as error:
            raise ValueError("Invalid Mozilla PEM certificate " + str(number)) from error
    result = dict(**identity, certificates=len(certificates))
    return (result, data) if with_bytes else result


def extra_notices(paths, inputs):
    result = {}
    names = {Path(name).name.casefold() for name in inputs if name.startswith("licenses/")}
    for path in paths:
        key = path.name.casefold()
        if key in names:
            raise ValueError("License basename collision: " + path.name)
        names.add(key)
        result["licenses/" + path.name] = required_bytes(path)
    return result


def write_inputs(folder, inputs):
    for name, data in inputs.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def deterministic_archive(folder, destination, epoch):
    with (
        destination.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=epoch) as zipped,
    ):
        with tarfile.open(fileobj=zipped, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for path in [folder, *sorted(folder.rglob("*"))]:
                name = (
                    folder.name
                    if path == folder
                    else folder.name + "/" + path.relative_to(folder).as_posix()
                )
                info = archive.gettarinfo(str(path), arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mtime = epoch
                info.mode = 0o755 if info.isdir() or path.stat().st_mode & 0o111 else 0o644
                if info.isfile():
                    with path.open("rb") as source:
                        archive.addfile(info, source)
                else:
                    archive.addfile(info)


def sync_path(path):
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def store_generation(archive, store, scratch, name):
    digest = file_hash(archive)
    generation = store / digest
    checksum = digest + "  " + name + "\n"
    if not generation.exists():
        candidate = scratch / "generation"
        candidate.mkdir()
        shutil.copyfile(archive, candidate / name)
        if file_hash(candidate / name) != digest:
            raise ValueError("Archive changed during publication: " + str(archive))
        (candidate / (name + ".sha256")).write_text(checksum)
        sync_path(candidate / name)
        sync_path(candidate / (name + ".sha256"))
        sync_path(candidate)
        os.rename(candidate, generation)
        sync_path(store)
    elif (file_hash(generation / name) != digest
          or (generation / (name + ".sha256")).read_text() != checksum):
        raise ValueError("Invalid stored archive generation: " + str(generation))
    return digest


def replace_link(scratch, destination, target):
    link = scratch / "link"
    link.symlink_to(target)
    os.replace(link, destination)
    sync_path(destination.parent)


GENERATION_GRACE = 7 * 24 * 60 * 60


def selected_generation(store, pointer):
    if pointer.is_symlink():
        digest = os.readlink(pointer)
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            generation = store / digest
            if generation.is_dir() and not generation.is_symlink():
                return digest
        raise ValueError("Invalid archive generation pointer: " + str(pointer))
    if pointer.exists():
        raise ValueError("Invalid archive generation pointer: " + str(pointer))
    return None


def archive_generation(path, name):
    if not re.fullmatch(r"[0-9a-f]{64}", path.name):
        return False
    archive, checksum = path / name, path / (name + ".sha256")
    expected = (path.name + "  " + name + "\n").encode()
    if {item.name for item in path.iterdir()} != {archive.name, checksum.name}:
        return False
    checksum_status = checksum.lstat()
    return (stat.S_ISREG(archive.lstat().st_mode)
            and stat.S_ISREG(checksum_status.st_mode)
            and checksum_status.st_size == len(expected)
            and checksum.read_bytes() == expected)


def retirement_marker(store, digest):
    return store / (".retired-" + digest)


def clear_retirement(marker):
    try:
        marker.unlink()
    except FileNotFoundError:
        return
    sync_path(marker.parent)


def update_previous(previous, scratch, old):
    try:
        status = previous.lstat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISLNK(status.st_mode):
            raise ValueError("Archive previous pointer is not a symlink: " + str(previous))
        if os.readlink(previous) == old:
            return
    replace_link(scratch, previous, old)


def prune_archive_store(store, scratch, name, current, previous):
    # Equal pointers mean a prior process stopped between the two updates.
    # Keep every generation until a later switch establishes a distinct pair.
    prune_generations = previous is not None and previous != current
    now = time.time()
    removed = False
    try:
        for path in store.iterdir():
            try:
                if path == scratch:
                    continue
                status = path.lstat()
                if not stat.S_ISDIR(status.st_mode):
                    continue
                if path.name.startswith(".stage-"):
                    if now - status.st_mtime < GENERATION_GRACE:
                        continue
                else:
                    if (not prune_generations or path.name in (current, previous)
                            or not re.fullmatch(r"[0-9a-f]{64}", path.name)):
                        continue
                    marker = retirement_marker(store, path.name)
                    try:
                        retired = marker.lstat()
                    except FileNotFoundError:
                        if not archive_generation(path, name):
                            continue
                        # A missing stamp also covers a crash after the selection
                        # switch and older stores that tracked age on the directory.
                        pending = scratch / "retired"
                        pending.write_bytes(b"")
                        os.utime(pending, (now, now))
                        sync_path(pending)
                        os.replace(pending, marker)
                        sync_path(store)
                        continue
                    if not stat.S_ISREG(retired.st_mode) or retired.st_size:
                        raise ValueError("Invalid archive retirement marker: " + str(marker))
                    if (now - retired.st_mtime < GENERATION_GRACE
                            or not archive_generation(path, name)):
                        continue
                    clear_retirement(marker)
                shutil.rmtree(path)
                removed = True
            except (OSError, ValueError) as error:
                print(f"Could not prune Tiger archive entry {path}: {error}", file=sys.stderr)
        if removed:
            sync_path(store)
    except OSError as error:
        print(f"Could not prune Tiger archive store {store}: {error}", file=sys.stderr)


def publish_archive(staged, final):
    """Pin each complete pair by digest and switch readers with one rename."""
    store = final.parent / ("." + final.name + ".generations")
    store.mkdir(exist_ok=True)
    if store.is_symlink():
        raise ValueError("Invalid archive generation store: " + str(store))
    sync_path(final.parent)
    current = store / "current"
    previous = store / "previous"
    checksum = final.with_name(final.name + ".sha256")
    public = (final, checksum)
    with (store / "publish.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=store) as work:
            scratch = Path(work)
            for path in public:
                target = store.name + "/current/" + path.name
                if path.is_symlink() and os.readlink(path) != target:
                    raise ValueError("Unexpected archive publication link: " + str(path))
            old = selected_generation(store, current)
            # A crash during adoption can leave one alias and one flat file. Both
            # must still describe the same old generation before conversion resumes.
            flat = [path for path in public if path.exists() and not path.is_symlink()]
            if flat:
                if not all(path.is_file() for path in public):
                    raise ValueError("Incomplete legacy archive and checksum")
                old = file_hash(final)
                if checksum.read_text() != old + "  " + final.name + "\n":
                    raise ValueError("Legacy archive/checksum mismatch")
                if current.is_symlink() and os.readlink(current) != old:
                    raise ValueError("Legacy archive conflicts with current generation")
                store_generation(final, store, scratch, final.name)
                if not current.is_symlink():
                    clear_retirement(retirement_marker(store, old))
                    replace_link(scratch, current, old)
            new = store_generation(staged, store, scratch, final.name)
            clear_retirement(retirement_marker(store, new))
            for path in public:
                if not path.is_symlink():
                    replace_link(scratch, path, store.name + "/current/" + path.name)
            if old != new:
                if old is not None:
                    update_previous(previous, scratch, old)
                replace_link(scratch, current, new)
            try:
                prior = selected_generation(store, previous)
            except (OSError, ValueError) as error:
                print(f"Could not prune Tiger archive generations: {error}", file=sys.stderr)
                prior = None
            prune_archive_store(store, scratch, final.name, new, prior)
