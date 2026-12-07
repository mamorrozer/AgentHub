"""Verify the checksum, inventory and identity of one AgentHub ZIP."""
from __future__ import annotations

import argparse
import hashlib
import json
import stat
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verify(archive: Path, extract_to: Path | None = None) -> dict:
    with archive.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    sidecar = archive.with_suffix(archive.suffix + ".sha256")
    require(sidecar.read_text(encoding="utf-8-sig").strip() == f"{digest}  {archive.name}",
            "ZIP does not match its SHA-256 sidecar")
    prefix = archive.stem + "/"
    with zipfile.ZipFile(archive) as package:
        entries = {}
        names = set()
        for item in package.infolist():
            require(item.filename.startswith(prefix) and not item.is_dir(),
                    "ZIP entry is outside the package or is not a file")
            name = item.filename.removeprefix(prefix)
            path = PurePosixPath(name)
            require(name == path.as_posix() and not path.is_absolute()
                    and name and all(part not in (".", "..") and part == part.rstrip(" .")
                                     and not PureWindowsPath(part).is_reserved() for part in path.parts)
                    and not any(char in name for char in "\\\\:")
                    and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG),
                    "Invalid ZIP entry")
            require(name.casefold() not in names, f"Duplicate ZIP entry: {name}")
            names.add(name.casefold())
            entries[name] = item

        version = json.loads(package.read(prefix + "VERSION.json"))
        manifest = json.loads(package.read(prefix + "MANIFEST.json"))
        for key in ("version", "build_id"):
            require(bool(version.get(key)) and version[key] == manifest.get(key),
                    f"Manifest and VERSION.json disagree on {key}")

        sums = {}
        for row in package.read(prefix + "SHA256SUMS").decode("utf-8-sig").splitlines():
            expected, name = row.split("  ", 1)
            require(name not in sums, f"Duplicate checksum entry: {name}")
            sums[name] = expected
        inventory = {entry["path"]: entry for entry in manifest["files"]}
        require(len(inventory) == len(manifest["files"]) == manifest.get("file_count"),
                "Manifest entry count mismatch")
        require(set(entries) == set(sums) | {"SHA256SUMS"} and "SHA256SUMS" not in sums,
                "Checksum inventory does not match the ZIP")
        require(set(sums) == set(inventory) | {"MANIFEST.json"} and "MANIFEST.json" not in inventory,
                "Manifest inventory does not match the ZIP")
        for name, expected in sums.items():
            with package.open(entries[name]) as handle:
                actual = hashlib.file_digest(handle, "sha256").hexdigest()
            require(actual == expected, f"Checksum mismatch: {name}")
            if name in inventory:
                entry = inventory[name]
                require(entry["sha256"] == actual and entry["bytes"] == entries[name].file_size,
                        f"Manifest mismatch: {name}")

        if extract_to is not None:
            extract_to.mkdir(parents=True, exist_ok=False)
            package.extractall(extract_to)

    return {"version": version["version"], "build_id": version["build_id"],
            "sha256": digest, "manifest_files": len(inventory), "checksums": len(sums)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--extract-to", type=Path)
    args = parser.parse_args()
    try:
        result = verify(args.archive, args.extract_to)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Verification failed: {error}\\n")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
