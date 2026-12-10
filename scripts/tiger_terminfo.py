"""Stage terminal descriptions in the layout used by Tiger ncurses."""

import os
import re
import shutil
from collections.abc import Mapping

REQUIRED = (
    "45/Eterm",
    "64/dumb",
    "65/eterm",
    "73/screen",
    "73/screen-256color",
    "76/vt100",
    "78/xterm",
    "78/xterm-256color",
    "78/xterm-color",
)
REBUILD = " Rebuild with python3 scripts/tiger.py sysroot, then build the Tiger application again."


def ncurses_layout(config_header):
    # ncurses selects LEAF_FMT with #if MIXEDCASE_FILENAMES.
    macro = re.search(r"^\s*#\s*define\s+MIXEDCASE_FILENAMES\s+(\S+)",
                      config_header.read_text(), re.MULTILINE)
    if macro is None or macro[1] == "0":
        return "hex"
    if macro[1] == "1":
        return "letter"
    raise ValueError("Unrecognized ncurses MIXEDCASE_FILENAMES setting")


def terminal_bucket(name):
    return f"{os.fsencode(name)[0]:02x}"


def entries(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Missing Tiger terminfo directory: " + str(root))
    for bucket in sorted(root.iterdir()):
        if bucket.name == ".DS_Store":
            continue
        if bucket.is_symlink() or not bucket.is_dir():
            raise ValueError("Unexpected Tiger terminfo path: " + bucket.name)
        for entry in sorted(bucket.iterdir()):
            if entry.name == ".DS_Store":
                continue
            if not entry.is_symlink() and not entry.is_file():
                raise ValueError("Unexpected Tiger terminfo path: " +
                                 entry.relative_to(root).as_posix())
            yield entry


def verify_hex_tree(root):
    for entry in entries(root):
        if entry.is_symlink() or entry.parent.name != terminal_bucket(entry.name):
            raise ValueError("Invalid Tiger hex terminfo entry: " +
                             entry.relative_to(root).as_posix())
    for name in REQUIRED:
        if not (root / name).is_file():
            raise ValueError("Missing required Tiger terminfo entry: " + name)


def normalize_terminfo(source, destination):
    source = source.resolve(strict=True)
    destination.mkdir(parents=True)
    excluded_aliases = []
    names = {}
    for entry in entries(source):
        bucket = terminal_bucket(entry.name)
        relative = entry.relative_to(source).as_posix()
        if entry.parent.name not in (entry.name[0], bucket):
            raise ValueError("Unexpected Tiger terminfo bucket: " + relative)
        try:
            target = entry.resolve(strict=True)
        except (OSError, RuntimeError):
            target = None
        if target is None or not target.is_relative_to(source) or not target.is_file():
            if not entry.is_symlink():
                raise ValueError("Unreadable Tiger terminfo entry: " + relative)
            excluded_aliases.append(relative)
            continue

        output = destination / bucket / entry.name
        # Different initials are already in separate hex buckets. Entries
        # within one bucket must also survive extraction onto HFS+.
        key = (bucket, entry.name.casefold())
        prior = names.get(key)
        if prior is not None:
            if prior.name != entry.name or prior.read_bytes() != target.read_bytes():
                raise ValueError("Conflicting Tiger terminfo entry: " + relative)
            continue
        output.parent.mkdir(exist_ok=True)
        shutil.copyfile(target, output)
        names[key] = output
    verify_hex_tree(destination)
    return excluded_aliases


def portable_terminfo(manifest):
    terminfo = manifest.get("terminfo")
    if not isinstance(terminfo, Mapping) or "layout" not in terminfo:
        raise ValueError("Tiger sysroot has no recorded terminfo layout." + REBUILD)
    if terminfo["layout"] != "hex":
        raise ValueError("Portable Tiger requires ncurses with hex terminfo." + REBUILD)
    aliases = terminfo.get("excluded_aliases")
    if not isinstance(aliases, (list, tuple)) or any(not isinstance(name, str) for name in aliases):
        raise ValueError("Invalid Tiger terminfo alias record." + REBUILD)
    return list(aliases)
