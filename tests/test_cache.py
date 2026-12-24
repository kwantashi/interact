import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from reportlab.pdfgen import canvas

from interact import cache
from interact.engine import run_graph
from interact.format import load_graph


ROOT = Path(__file__).resolve().parents[1]


def _create_image_pdf(path: Path, text: str, color: tuple[int, int, int]) -> None:
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    image_path = path.with_name(f"{path.stem}-image.png")
    Image.new("RGB", (32, 24), color).save(image_path)
    document = canvas.Canvas(str(path), pagesize=(300, 400), invariant=1)
    document.drawString(20, 360, text)
    document.drawImage(ImageReader(str(image_path)), 20, 100, width=160, height=120)
    document.showPage()
    document.save()
    image_path.unlink()


def _create_text_pdf(path: Path, text: str) -> None:
    document = canvas.Canvas(str(path), pagesize=(300, 400), invariant=1)
    document.drawString(20, 360, text)
    document.showPage()
    document.save()


def _create_recipe(path: Path, source: str, image_branch: bool) -> None:
    nodes = [
        {
            "id": "source",
            "type": "pdf_source",
            "type_version": 1,
            "name": "Source",
            "params": {"path": source, "sha256": None},
        },
        {
            "id": "extract",
            "type": "extract_text",
            "type_version": 1,
            "name": "Text",
            "params": {},
        },
        {
            "id": "viewer",
            "type": "viewer",
            "type_version": 1,
            "name": "Viewer",
            "params": {},
        },
    ]
    links = [
        {
            "from": {"node": "source", "port": "document"},
            "to": {"node": "extract", "port": "document"},
        },
        {
            "from": {"node": "extract", "port": "text"},
            "to": {"node": "viewer", "port": "content"},
        },
    ]
    if image_branch:
        nodes.extend(
            [
                {
                    "id": "images",
                    "type": "extract_images",
                    "type_version": 1,
                    "name": "Images",
                    "params": {},
                },
                {
                    "id": "gallery",
                    "type": "gallery",
                    "type_version": 1,
                    "name": "Gallery",
                    "params": {},
                },
            ]
        )
        links.extend(
            [
                {
                    "from": {"node": "source", "port": "document"},
                    "to": {"node": "images", "port": "document"},
                },
                {
                    "from": {"node": "images", "port": "images"},
                    "to": {"node": "gallery", "port": "images"},
                },
            ]
        )
    path.write_text(
        json.dumps({"format_version": 1, "nodes": nodes, "links": links}),
        encoding="utf-8",
    )


def _cli(*arguments: object) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "interact", *map(str, arguments)],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )


def _entry_path(home: Path, kind: str, key: dict) -> Path:
    digest = cache._key_digest(key)
    assert digest is not None
    return home / "cache" / "results" / kind / f"{digest}.entry"


def test_png_cache_is_byte_identical_when_warm_and_rebuilds_corruption(tmp_path):
    from interact.export import export_result

    pdf_path = tmp_path / "source.pdf"
    _create_image_pdf(pdf_path, "same image", (20, 60, 100))
    recipe = tmp_path / "recipe.interact"
    _create_recipe(recipe, "source.pdf", image_branch=True)
    graph = load_graph(recipe)
    result = run_graph(graph, recipe)
    home = tmp_path / "home"

    cold = export_result(result, tmp_path / "cold", cache_home=home)
    warm = export_result(result, tmp_path / "warm", cache_home=home)

    assert [path.read_bytes() for path in cold] == [
        path.read_bytes() for path in warm
    ]
    reference = result["galleries"][0]["images"][0]
    key = cache.png_key(reference)
    entry_path = _entry_path(home, "png", key)
    contents = entry_path.read_bytes()
    header, payload = contents.split(b"\n", 1)
    entry_path.write_bytes(header + b"\n" + payload[:-1] + bytes([payload[-1] ^ 1]))

    rebuilt = export_result(result, tmp_path / "rebuilt", cache_home=home)

    assert [path.read_bytes() for path in cold] == [
        path.read_bytes() for path in rebuilt
    ]
    assert cache.read(home, "png", key) is not None


def test_text_cache_misses_for_changed_source_and_rebuilds_corruption(tmp_path):
    pdf_path = tmp_path / "source.pdf"
    _create_text_pdf(pdf_path, "original text")
    recipe = tmp_path / "recipe.interact"
    _create_recipe(recipe, "source.pdf", image_branch=False)
    graph = load_graph(recipe)
    home = tmp_path / "home"

    first = run_graph(graph, recipe, library_home=home)

    assert first["viewer_texts"] == ["original text"]
    text_entries = list((home / "cache" / "results" / "text").glob("*.entry"))
    assert len(text_entries) == 1
    entry_path = text_entries[0]
    contents = entry_path.read_bytes()
    header, payload = contents.split(b"\n", 1)
    entry_path.write_bytes(header + b"\n" + payload[:-1] + bytes([payload[-1] ^ 1]))

    rebuilt = run_graph(graph, recipe, library_home=home)

    assert rebuilt["viewer_texts"] == ["original text"]
    assert len(list((home / "cache" / "results" / "text").glob("*.entry"))) == 1

    replacement = tmp_path / "replacement.pdf"
    _create_text_pdf(replacement, "changed text")
    pdf_path.write_bytes(replacement.read_bytes())
    changed = run_graph(graph, recipe, library_home=home)

    assert changed["viewer_texts"] == ["changed text"]
    assert len(list((home / "cache" / "results" / "text").glob("*.entry"))) == 2


def test_cache_limit_evicts_pngs_first_then_other_entries_by_lru(
    tmp_path,
    monkeypatch,
):
    home = tmp_path / "home"
    monkeypatch.setenv("INTERACT_CACHE_MAX_MB", "2")
    png_old_key = {
        "source_sha256": "a" * 64,
        "page": 1,
        "image_index": 1,
        "version": 1,
    }
    png_new_key = {**png_old_key, "image_index": 2}
    text_old_key = {
        "source_sha256": "b" * 64,
        "node_type": "extract_text",
        "node_version": 1,
        "params": {},
    }
    cache.write(home, "png", png_old_key, b"p" * (100 * 1024))
    cache.write(home, "png", png_new_key, b"p" * (100 * 1024))
    cache.write(home, "text", text_old_key, b"t" * (1000 * 1024))
    manifest_path = home / "cache" / "manifests" / "manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_bytes(b"m" * (900 * 1024))

    png_old_path = _entry_path(home, "png", png_old_key)
    png_new_path = _entry_path(home, "png", png_new_key)
    text_old_path = _entry_path(home, "text", text_old_key)
    for path, atime in (
        (png_old_path, 10),
        (png_new_path, 20),
        (text_old_path, 30),
        (manifest_path, 40),
    ):
        os.utime(path, ns=(atime * 1_000_000_000, path.stat().st_mtime_ns))

    cache.enforce_limit(home)

    assert not png_old_path.exists()
    assert png_new_path.exists()
    assert text_old_path.exists()
    assert manifest_path.exists()

    text_new_key = {**text_old_key, "source_sha256": "c" * 64}
    cache.write(home, "text", text_new_key, b"n" * (200 * 1024))
    text_new_path = _entry_path(home, "text", text_new_key)
    os.utime(
        text_new_path,
        ns=(50 * 1_000_000_000, text_new_path.stat().st_mtime_ns),
    )

    cache.enforce_limit(home)

    assert not png_new_path.exists()
    assert not text_old_path.exists()
    assert text_new_path.exists()
    assert manifest_path.exists()


def test_cache_thumbnail_entries_share_non_png_eviction_priority(
    tmp_path,
    monkeypatch,
):
    home = tmp_path / "home"
    monkeypatch.setenv("INTERACT_CACHE_MAX_MB", "1")
    png_key = {
        "source_sha256": "a" * 64,
        "page": 1,
        "image_index": 1,
        "version": 1,
    }
    thumb_key = {**png_key, "max_size": 256}
    text_key = {
        "source_sha256": "b" * 64,
        "node_type": "extract_text",
        "node_version": 1,
        "params": {},
    }
    cache.write(home, "png", png_key, b"p" * (500 * 1024))
    cache.write(home, "thumb", thumb_key, b"h" * (500 * 1024))
    cache.write(home, "text", text_key, b"t" * (200 * 1024))

    png_path = _entry_path(home, "png", png_key)
    thumb_path = _entry_path(home, "thumb", thumb_key)
    text_path = _entry_path(home, "text", text_key)
    for path, atime in ((png_path, 10), (thumb_path, 20), (text_path, 30)):
        os.utime(path, ns=(atime * 1_000_000_000, path.stat().st_mtime_ns))

    cache.enforce_limit(home)

    assert not png_path.exists()
    assert thumb_path.exists()
    assert text_path.exists()


def test_cache_status_clear_and_missing_directory(tmp_path):
    home = tmp_path / "home"
    library_file = home / "library" / "keep.pdf"
    library_file.parent.mkdir(parents=True)
    library_file.write_bytes(b"library")
    export_file = tmp_path / "export" / "keep.png"
    export_file.parent.mkdir()
    export_file.write_bytes(b"export")

    assert _cli("cache", "clear", "--home", home).returncode == 0
    status = _cli("cache", "status", "--home", home)
    assert status.returncode == 0
    assert b"Cache entries: 0" in status.stdout

    manifest = home / "cache" / "manifests" / "one.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_bytes(b"manifest")
    status = _cli("cache", "status", "--home", home)
    assert b"Cache entries: 1" in status.stdout

    cleared = _cli("cache", "clear", "--home", home)

    assert cleared.returncode == 0
    assert not (home / "cache").exists()
    assert library_file.read_bytes() == b"library"
    assert export_file.read_bytes() == b"export"
    assert _cli("cache", "clear", "--home", home).returncode == 0


def test_cache_key_uses_actual_source_sha_and_zero_disables_cache(
    tmp_path,
    monkeypatch,
):
    home = tmp_path / "home"
    first_digest = hashlib.sha256(b"first PDF").hexdigest()
    changed_digest = hashlib.sha256(b"changed PDF").hexdigest()
    first_key = cache.text_key(first_digest, "extract_text", 1, {})
    changed_key = cache.text_key(changed_digest, "extract_text", 1, {})
    cache.write(home, "text", first_key, b"cached")

    assert cache.read(home, "text", first_key) == b"cached"
    assert cache.read(home, "text", changed_key) is None

    monkeypatch.setenv("INTERACT_CACHE_MAX_MB", "0")
    cache.write(home, "text", changed_key, b"disabled")
    assert cache.read(home, "text", changed_key) is None


def test_cache_hit_refreshes_last_used_and_write_failure_is_ignored(
    tmp_path,
    monkeypatch,
):
    home = tmp_path / "home"
    key = {
        "source_sha256": "d" * 64,
        "node_type": "extract_text",
        "node_version": 1,
        "params": {},
    }
    cache.write(home, "text", key, b"cached")
    entry_path = _entry_path(home, "text", key)
    old_atime = 1_000_000_000
    os.utime(
        entry_path,
        ns=(old_atime, entry_path.stat().st_mtime_ns),
    )

    assert cache.read(home, "text", key) == b"cached"
    assert entry_path.stat().st_atime_ns > old_atime

    def fail_mkstemp(*_args, **_kwargs):
        raise OSError("simulated cache write failure")

    monkeypatch.setattr(cache.tempfile, "mkstemp", fail_mkstemp)
    cache.write(home, "text", {**key, "source_sha256": "e" * 64}, b"ignored")


def test_warm_export_never_renders(tmp_path, monkeypatch):
    import interact.export as export_module

    _create_image_pdf(tmp_path / "source.pdf", "same image", (20, 60, 100))
    recipe = tmp_path / "recipe.interact"
    _create_recipe(recipe, "source.pdf", image_branch=True)
    result = run_graph(load_graph(recipe), recipe)
    home = tmp_path / "home"
    export_module.export_result(result, tmp_path / "cold", cache_home=home)

    def fail(*_args, **_kwargs):
        raise AssertionError("warm export rendered an image")

    monkeypatch.setattr(export_module, "_render_pdf_image", fail)
    outputs = export_module.export_result(result, tmp_path / "warm", cache_home=home)

    assert any(path.suffix == ".png" for path in outputs)