"""Shared fail-closed inputs and deterministic archives for Tiger distributions."""

import errno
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
import uuid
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
        full_sync = getattr(fcntl, "F_FULLFSYNC", None)
        if full_sync is not None:
            try:
                fcntl.fcntl(descriptor, full_sync)
            except OSError as error:
                if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.EOPNOTSUPP,
                                       errno.ENOTTY, errno.ENOSYS):
                    raise
            else:
                return
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def archive_checksum_matches(path, expected):
    status = path.lstat()
    return (stat.S_ISREG(status.st_mode) and status.st_size == len(expected)
            and path.read_bytes() == expected)


def archive_generation_members(path, expected):
    members = {entry.name for entry in path.iterdir()}
    if members == expected | {".DS_Store"}:
        try:
            status = (path / ".DS_Store").lstat()
        except FileNotFoundError:
            # Finder can remove its sidecar without taking the publication lock.
            return expected
        if stat.S_ISREG(status.st_mode):
            return expected
    return members


def store_generation(archive, store, scratch, name):
    digest = file_hash(archive)
    generation = store / digest
    checksum_name = name + ".sha256"
    expected = {name, checksum_name}
    checksum = (digest + "  " + name + "\n").encode()
    invalid = "Invalid stored archive generation: " + str(generation)
    stored_archive, stored_checksum = generation / name, generation / checksum_name
    try:
        status = generation.lstat()
    except FileNotFoundError:
        members = set()
    else:
        if not stat.S_ISDIR(status.st_mode):
            raise ValueError(invalid)
        try:
            members = archive_generation_members(generation, expected)
            if (members - expected
                    or (name in members and (not stat.S_ISREG(stored_archive.lstat().st_mode)
                                            or file_hash(stored_archive) != digest))
                    or (checksum_name in members and not archive_checksum_matches(stored_checksum, checksum))):
                raise ValueError(invalid)
        except FileNotFoundError as error:
            raise FileNotFoundError(error.errno, "Archive generation changed during inspection. Retry publication.",
                                    str(generation)) from error
    missing = expected - members
    if not missing:
        # A previous repair may have inserted the final member before a sync failed.
        sync_path(generation)
        sync_path(store)
        return digest

    candidate = scratch / ("generation-" + digest)
    candidate.mkdir()
    if name in missing:
        shutil.copyfile(archive, candidate / name)
        if file_hash(candidate / name) != digest:
            raise ValueError("Archive changed during publication: " + str(archive))
        sync_path(candidate / name)
    if checksum_name in missing:
        (candidate / checksum_name).write_bytes(checksum)
        sync_path(candidate / checksum_name)
    if members:
        # An older publisher could stop after deleting one member. Preserve the surviving file.
        missing_name = missing.pop()
        destination = generation / missing_name
        try:
            os.link(candidate / missing_name, destination)
        except FileExistsError as error:
            raise FileExistsError(error.errno, "Archive generation member appeared during repair",
                                  str(destination)) from error
        except OSError as error:
            reason = error.strerror or str(error)
            raise OSError(error.errno, f"Could not install archive generation member by hard link ({reason})",
                          str(destination)) from error
        sync_path(generation)
    else:
        # Rename a complete pair into place, also replacing an empty legacy generation.
        sync_path(candidate)
        os.rename(candidate, generation)
    sync_path(store)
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
    members = {archive.name, checksum.name}
    expected = (path.name + "  " + name + "\n").encode()
    if archive_generation_members(path, members) != members:
        return False
    return (stat.S_ISREG(archive.lstat().st_mode)
            and archive_checksum_matches(checksum, expected))


def retirement_marker(store, digest):
    return store / (".retired-" + digest)


def is_retirement_marker(status):
    return stat.S_ISREG(status.st_mode) and status.st_size == 0


def clear_retirement(marker):
    try:
        if stat.S_ISDIR(marker.lstat().st_mode):
            print(f"Could not clear Tiger archive retirement marker {marker}: is a directory",
                  file=sys.stderr)
            return
        marker.unlink()
    except FileNotFoundError:
        return
    sync_path(marker.parent)


def stamp_retirement(scratch, marker, stamp_ns):
    pending = scratch / "retired"
    pending.write_bytes(b"")
    os.utime(pending, ns=(stamp_ns, stamp_ns))
    sync_path(pending)
    os.replace(pending, marker)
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


def remove_pruned_generation(path, name):
    allowed = {name, name + ".sha256", ".DS_Store"}
    # Anchor lookups and unlinks to the same directory even if its path changes.
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        entries = os.listdir(descriptor)
        for entry in entries:
            if entry not in allowed or not stat.S_ISREG(os.lstat(entry, dir_fd=descriptor).st_mode):
                raise ValueError(f"Unexpected entry in parked archive generation: {entry!r}")
        # A previous attempt may already have unlinked some members. An unlisted
        # entry added during this pass will keep rmdir from removing the directory.
        for entry in entries:
            try:
                os.unlink(entry, dir_fd=descriptor)
            except FileNotFoundError:
                continue
        path.rmdir()
    finally:
        os.close(descriptor)


def prune_archive_store(store, scratch, name, current, previous):
    # Equal pointers mean a prior process stopped between the two updates.
    # Keep every generation until a later switch establishes a distinct pair.
    prune_generations = previous is not None and previous != current
    now = int(time.time() * 1_000_000_000)
    grace = GENERATION_GRACE * 1_000_000_000
    removed = False
    try:
        for path in store.iterdir():
            try:
                if path == scratch:
                    continue
                try:
                    status = path.lstat()
                except FileNotFoundError:
                    # Pruning a generation can remove a marker already listed here.
                    continue
                if not stat.S_ISDIR(status.st_mode):
                    match = re.fullmatch(r"\.retired-([0-9a-f]{64})", path.name)
                    if match and is_retirement_marker(status):
                        try:
                            (store / match[1]).lstat()
                        except FileNotFoundError:
                            clear_retirement(path)
                    continue
                if path.name.startswith(".stage-"):
                    if now - status.st_mtime_ns < grace:
                        continue
                    shutil.rmtree(path)
                    removed = True
                    continue
                if re.fullmatch(r"\.pruning-[0-9a-f]{64}(?:-[0-9a-f]{32})?", path.name):
                    # A previous prune moved this generation out of the reader namespace.
                    sync_path(store)
                else:
                    if (not prune_generations or path.name in (current, previous)
                            or not re.fullmatch(r"[0-9a-f]{64}", path.name)):
                        continue
                    marker = retirement_marker(store, path.name)
                    try:
                        retired = marker.lstat()
                    except FileNotFoundError:
                        retired = None
                    if retired is not None and not is_retirement_marker(retired):
                        raise ValueError("Invalid archive retirement marker: " + str(marker))
                    # Older publishers timestamp the directory when it leaves the pair.
                    if retired is None or status.st_mtime_ns > retired.st_mtime_ns:
                        if archive_generation(path, name):
                            stamp_retirement(scratch, marker, max(now, status.st_mtime_ns))
                        continue
                    if now - retired.st_mtime_ns < grace or not archive_generation(path, name):
                        continue
                    pending = path.with_name(f".pruning-{path.name}-{uuid.uuid4().hex}")
                    pending.mkdir()
                    path.rename(pending)
                    path = pending
                    sync_path(store)
                    clear_retirement(marker)
                remove_pruned_generation(path, name)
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
            adopting = False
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
                adopting = not current.is_symlink()
            new = store_generation(staged, store, scratch, final.name)
            prior = os.readlink(previous) if previous.is_symlink() else ""
            if not re.fullmatch(r"[0-9a-f]{64}", prior):
                prior = None
            # A previous publisher may have selected a digest without clearing its stamp.
            for digest in dict.fromkeys((old, prior, new)):
                if digest is not None:
                    clear_retirement(retirement_marker(store, digest))
            if adopting:
                replace_link(scratch, current, old)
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
