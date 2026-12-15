"""Tests for the helper script that finds the API key in a copy of the Q-Park app."""

from compression import zstd
import importlib.util
import io
from pathlib import Path
import zipfile

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "find_api_key.py"
spec = importlib.util.spec_from_file_location("find_api_key", SCRIPT)
assert spec is not None
assert spec.loader is not None
find_api_key = importlib.util.module_from_spec(spec)
spec.loader.exec_module(find_api_key)

PRODUCTION_KEY = "0123456789abcdef0123456789abcdef"
TEST_KEY = "fedcba9876543210fedcba9876543210"
OTHER_KEY = "aaaaaaaabbbbbbbbccccccccdddddddd"


def _configuration(*pairs: tuple[str, str]) -> bytes:
    """Return the JSON text the app embeds: one entry per service address and key."""
    entries = ",\n".join(f'{{"Type": 0,\n "BaseAddress": "{address}",\n "ApiKey": "{key}"}}' for address, key in pairs)
    return f'{{"ClientConfigurations": [{entries}]}}'.encode()


PRODUCTION = _configuration(
    ("https://cloudapi-prod.q-park.com/locations/", PRODUCTION_KEY),
    ("https://cloudapi-prod.q-park.com/mstpsessiontracking/", PRODUCTION_KEY),
    ("https://cloudapi-test.q-park.com/locations/", TEST_KEY),
)


def _store(assembly: bytes, *, compressed: bool) -> bytes:
    """Return a stand-in for libassembly-store.so with the assembly between other bytes."""
    body = zstd.compress(assembly) if compressed else assembly
    return b"\x7fELF" + b"\x00" * 64 + b"junk" + ZSTD_MAGIC_IN_JUNK + body + b"\x00" * 32


ZSTD_MAGIC_IN_JUNK = b"\x28\xb5\x2f\xfd-not-a-frame-"  # the magic number alone must not stop the search


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _xapk(tmp_path: Path, store: bytes) -> Path:
    """Return an .xapk (a zip) that holds an .apk (a zip) with the store, as the real package does."""
    apk = _zip({"AndroidManifest.xml": b"<manifest/>", "lib/arm64-v8a/libassembly-store.so": store})
    path = tmp_path / "qpark.xapk"
    path.write_bytes(_zip({"manifest.json": b"{}", "config.arm64_v8a.apk": apk, "icon.png": b"png"}))
    return path


def test_finds_the_production_key_in_a_compressed_assembly_inside_an_xapk(tmp_path: Path) -> None:
    # Arrange
    package = _xapk(tmp_path, _store(PRODUCTION, compressed=True))

    # Act
    keys = find_api_key.find_api_keys(package)

    # Assert: the test environment key in the same file is not offered.
    assert keys == {PRODUCTION_KEY}


def test_finds_a_key_that_is_not_compressed(tmp_path: Path) -> None:
    package = _xapk(tmp_path, _store(PRODUCTION, compressed=False))

    assert find_api_key.find_api_keys(package) == {PRODUCTION_KEY}


def test_finds_the_key_in_a_plain_apk(tmp_path: Path) -> None:
    path = tmp_path / "qpark.apk"
    path.write_bytes(_zip({"lib/arm64-v8a/libassembly-store.so": _store(PRODUCTION, compressed=True)}))

    assert find_api_key.find_api_keys(path) == {PRODUCTION_KEY}


def test_finds_the_key_in_an_unpacked_folder(tmp_path: Path) -> None:
    folder = tmp_path / "unpacked" / "lib" / "arm64-v8a"
    folder.mkdir(parents=True)
    (folder / "libassembly-store.so").write_bytes(_store(PRODUCTION, compressed=True))
    (folder / "notes.txt").write_text(PRODUCTION.decode(), encoding="utf-8")  # not a file type that is searched

    assert find_api_key.find_api_keys(tmp_path / "unpacked") == {PRODUCTION_KEY}


def test_finds_the_key_in_a_single_assembly_file(tmp_path: Path) -> None:
    path = tmp_path / "assembly.bin"
    path.write_bytes(b"MZ" + PRODUCTION)

    assert find_api_key.find_api_keys(path) == {PRODUCTION_KEY}


def test_keys_are_returned_in_lower_case(tmp_path: Path) -> None:
    upper = _configuration(("https://cloudapi-prod.q-park.com/locations/", PRODUCTION_KEY.upper()))
    package = _xapk(tmp_path, _store(upper, compressed=True))

    assert find_api_key.find_api_keys(package) == {PRODUCTION_KEY}


def test_a_package_without_the_configuration_has_no_key(tmp_path: Path) -> None:
    other = _configuration(("https://cloudapi-test.q-park.com/locations/", TEST_KEY))
    package = _xapk(tmp_path, _store(other, compressed=True))

    assert find_api_key.find_api_keys(package) == set()


def test_a_key_of_the_wrong_length_is_not_taken(tmp_path: Path) -> None:
    short = _configuration(("https://cloudapi-prod.q-park.com/locations/", PRODUCTION_KEY[:31]))
    package = _xapk(tmp_path, _store(short, compressed=True))

    assert find_api_key.find_api_keys(package) == set()


def test_main_prints_the_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    package = _xapk(tmp_path, _store(PRODUCTION, compressed=True))

    code = find_api_key.main([str(package)])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == PRODUCTION_KEY + "\n"
    assert captured.err == ""


def test_main_lists_every_key_when_there_are_several(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    two = _configuration(
        ("https://cloudapi-prod.q-park.com/locations/", PRODUCTION_KEY),
        ("https://cloudapi-prod.q-park.com/stp/", OTHER_KEY),
    )
    package = _xapk(tmp_path, _store(two, compressed=True))

    code = find_api_key.main([str(package)])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.split() == sorted([PRODUCTION_KEY, OTHER_KEY])
    assert "Found 2 different keys" in captured.err


def test_main_explains_when_nothing_is_found(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "other.apk"
    path.write_bytes(_zip({"classes.dex": b"dex"}))

    code = find_api_key.main([str(path)])

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "No API key for cloudapi-prod.q-park.com found" in captured.err


def test_main_reports_a_missing_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = find_api_key.main([str(tmp_path / "missing.xapk")])

    assert code == 1
    assert "missing.xapk does not exist" in capsys.readouterr().err
