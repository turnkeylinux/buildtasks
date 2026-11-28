#!/usr/bin/env python3
"""Compare selected source files and an extracted server-image bundle."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile


def selection(path):
    data = path.read_bytes()
    if not data or not data.endswith(b"\0"):
        raise ValueError("source list must contain NUL-terminated paths")
    names = [os.fsdecode(item) for item in data.split(b"\0") if item]
    if len(names) != len(set(names)):
        raise ValueError("duplicate source path")
    for name in names:
        if (name.startswith("/") or any(part in ("", ".", "..", ".git") for part in name.split("/"))
                or str(PurePosixPath(name)) != name):
            raise ValueError(f"unsafe source path: {name!r}")
    return names


def entry(root, name, require_root=False):
    path = root / name
    metadata = path.lstat()
    if require_root and (metadata.st_uid != 0 or metadata.st_gid != 0):
        raise ValueError(f"bundle is not owned by root: {name}")
    if stat.S_ISLNK(metadata.st_mode):
        return {"type": "symlink", "target": os.readlink(path)}
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"unsupported file: {name}")
    if require_root:
        expected_mode = 0o755 if metadata.st_mode & 0o111 else 0o644
        if stat.S_IMODE(metadata.st_mode) != expected_mode:
            raise ValueError(f"unexpected bundle mode: {name}")
    return {"type": "file", "executable": bool(metadata.st_mode & 0o111),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def archive_digest(source, names):
    """Reconstruct the documented working-tree archive independently."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name in names:
            path = source / name
            mode = path.lstat().st_mode
            info = tarfile.TarInfo(name)
            if stat.S_ISLNK(mode):
                info.type = tarfile.SYMTYPE
                info.linkname = os.readlink(path)
                archive.addfile(info)
            elif stat.S_ISREG(mode):
                info.mode = 0o755 if mode & 0o111 else 0o644
                content = path.read_bytes()
                info.size = len(content)
                archive.addfile(info, io.BytesIO(content))
            else:
                raise ValueError(f"unsupported file: {name}")
    return hashlib.sha256(data.getvalue()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--paths", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--mode", choices=("clean", "dirty", "export"))
    parser.add_argument("--head")
    args = parser.parse_args()
    names = selection(args.paths)
    entries = {name: entry(args.source, name) for name in names}
    snapshot = {"entries": entries, "archive_sha256": archive_digest(args.source, names)}
    if args.snapshot:
        args.manifest.write_text(json.dumps(snapshot, sort_keys=True, indent=2) + "\n")
        return
    if snapshot != json.loads(args.manifest.read_text()):
        raise ValueError("selected input changed during build")
    if not args.root or not args.mode or not args.head:
        parser.error("verification needs --root, --mode and --head")
    bundle = args.root / "usr/src/core"
    for directory in [bundle, *[path for path in bundle.rglob("*") if path.is_dir() and not path.is_symlink()]]:
        metadata = directory.stat()
        if metadata.st_uid != 0 or metadata.st_gid != 0 or stat.S_IMODE(metadata.st_mode) != 0o755:
            raise ValueError(f"unexpected bundle directory ownership or mode: {directory}")
    actual = {str(path.relative_to(bundle)) for path in bundle.rglob("*")
              if not path.is_dir() or path.is_symlink()}
    if actual != set(names):
        raise ValueError("bundle paths differ from selected input")
    for name in names:
        if entry(bundle, name, require_root=True) != entries[name]:
            raise ValueError(f"bundle differs from selected input: {name}")
    meta = json.loads((args.root / "usr/src/.turnkey-source/core.json").read_text())
    metadata_path = args.root / "usr/src/.turnkey-source/core.json"
    metadata_stat = metadata_path.stat()
    if (metadata_stat.st_uid != 0 or metadata_stat.st_gid != 0 or
            stat.S_IMODE(metadata_stat.st_mode) != 0o644):
        raise ValueError("unexpected source identity ownership or mode")
    if (meta.get("app") != "core" or not re.fullmatch(r"[0-9a-f]{64}", meta.get("archive_sha256", ""))
            or meta["archive_sha256"] != snapshot["archive_sha256"]):
        raise ValueError("invalid source identity")
    if args.mode == "export":
        if (meta.get("method") != "selected-working-tree" or
                meta.get("selection") != "caller-supplied-path-list" or
                meta.get("untracked_included") != "not-verified"):
            raise ValueError("export provenance is incorrect")
    elif (meta.get("method") != "tracked-working-tree-at-packaging" or
          meta.get("head") != args.head or
          meta.get("tracked_dirty") is not (args.mode == "dirty") or
          meta.get("untracked_included") is not False):
        raise ValueError("Git source provenance is incorrect")
    sentinel = bundle / "SOURCE-BUNDLE-UNTRACKED-SENTINEL"
    if sentinel.exists() or sentinel.is_symlink():
        raise ValueError("untracked sentinel leaked into bundle")
    print(f"PASS {args.mode}: {len(names)} source files and provenance")


if __name__ == "__main__":
    main()
