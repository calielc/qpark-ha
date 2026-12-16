"""Find the API key of the Q-Park app in your own copy of the app package.

The Q-Park app sends one API Management subscription key (header `Ocp-Apim-Subscription-Key`) with every request.
The key is the same for every user and ships inside the app, in a JSON configuration with the address of each
service. The .NET assemblies of the app are Zstandard compressed inside `libassembly-store.so`, so a plain text
search of the package does not find it. This script opens the package, decompresses the assemblies and reads the
key of the production services.

Usage: python scripts/find_api_key.py path/to/qpark.xapk

The path can be an .xapk, .apk or .apks file, or a folder with the unpacked package. The script needs Python 3.14
or newer (the standard library reads Zstandard) and reads files only. It never contacts Q-Park.
"""

import argparse
from collections.abc import Iterator
from compression import zstd
import contextlib
import io
from pathlib import Path
import re
import sys
import zipfile

PRODUCTION_HOST = "cloudapi-prod.q-park.com"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
MAX_FRAME_BYTES = 64_000_000
ARCHIVE_SUFFIXES = (".apk", ".xapk", ".apks", ".aab", ".zip")
ASSEMBLY_SUFFIXES = (".so", ".dll", ".blob")
CONFIGURATION = re.compile(
    rb'"BaseAddress"\s*:\s*"https://'
    + re.escape(PRODUCTION_HOST.encode())
    + rb'/[^"]*"\s*,\s*"ApiKey"\s*:\s*"([0-9a-fA-F]{32})"'
)


def _from_zip(archive: zipfile.ZipFile) -> Iterator[bytes]:
    """Yield the files of an archive that can hold the configuration, and look inside nested archives."""
    for info in archive.infolist():
        name = info.filename.lower()
        if name.endswith(ARCHIVE_SUFFIXES):
            with archive.open(info) as inner:
                data = inner.read()
            if zipfile.is_zipfile(io.BytesIO(data)):
                with zipfile.ZipFile(io.BytesIO(data)) as nested:
                    yield from _from_zip(nested)
        elif name.endswith(ASSEMBLY_SUFFIXES):
            yield archive.read(info)


def _blobs(path: Path) -> Iterator[bytes]:
    """Yield the contents of every file that can hold the configuration."""
    if path.is_dir():
        for item in sorted(path.rglob("*")):
            if item.is_file() and item.name.lower().endswith(ARCHIVE_SUFFIXES + ASSEMBLY_SUFFIXES):
                yield from _blobs(item)
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            yield from _from_zip(archive)
    else:
        yield path.read_bytes()


def _decompressed(data: bytes) -> Iterator[bytes]:
    """Yield the data itself and the content of every Zstandard frame in it."""
    yield data
    position = data.find(ZSTD_MAGIC)
    while position >= 0:
        with contextlib.suppress(zstd.ZstdError):  # the magic number can come up in other data
            yield zstd.ZstdDecompressor().decompress(data[position : position + MAX_FRAME_BYTES])
        position = data.find(ZSTD_MAGIC, position + len(ZSTD_MAGIC))


def find_api_keys(path: Path) -> set[str]:
    """Return the API keys of the production services found in the package."""
    return {
        match.decode().lower()
        for blob in _blobs(path)
        for content in _decompressed(blob)
        for match in CONFIGURATION.findall(content)
    }


def main(argv: list[str] | None = None) -> int:
    """Print the key and return 0, or explain what went wrong and return 1."""
    parser = argparse.ArgumentParser(description="Find the API key of the Q-Park app in a copy of the app package.")
    parser.add_argument(
        "package", type=Path, help="the .xapk, .apk or .apks file, or the folder of the unpacked package"
    )
    path = parser.parse_args(argv).package
    if not path.exists():
        print(f"{path} does not exist.", file=sys.stderr)
        return 1
    keys = find_api_keys(path)
    if not keys:
        print(f"No API key for {PRODUCTION_HOST} found. Is this the Q-Park app package, for Android?", file=sys.stderr)
        return 1
    if len(keys) > 1:
        print(f"Found {len(keys)} different keys for {PRODUCTION_HOST}; try each one:", file=sys.stderr)
    print("\n".join(sorted(keys)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
