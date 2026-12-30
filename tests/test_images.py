import hashlib
from io import BytesIO
import json
import os
import subprocess
import sys
from pathlib import Path
from threading import Event

import pypdfium2
from PIL import Image
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from interact import cache
from interact.errors import ExportCancelled, ExportProblem
import interact.export as export_module
from interact.export import export_result
from interact.cli import main as cli_main
from interact.engine import run_graph
from interact.format import load_graph
from interact.manifest import load_or_build_manifest
from interact.nodes import extract_images
from interact.thumbnails import render_thumbnails


ROOT = Path(__file__).resolve().parents[1]


def create_image_pdf(path, with_text=True, transparent=False):
    image_path = path.with_name("source-image.png")
    if transparent:
        image = Image.new("RGBA", (4, 3), (255, 0, 0, 255))
        image.putpixel((0, 0), (0, 255, 0, 0))
        image.putpixel((1, 0), (0, 0, 255, 128))
        image.save(image_path)
    else:
        Image.new("RGB", (4, 3), (20, 40, 60)).save(image_path)

    document = canvas.Canvas(str(path), pagesize=(300, 400))
    if with_text:
        document.drawString(20, 360, "image branch")
    document.beginForm("inner", 0, 0, 50, 50)
    document.drawImage(
        ImageReader(str(image_path)),
        2,
        4,
        width=30,
        height=40,
        mask="auto",
    )
    document.endForm()
    document.beginForm("outer", 0, 0, 100, 100)
    document.translate(10, 20)
    document.doForm("inner")
    document.endForm()
    document.doForm("outer")
    document.drawImage(ImageReader(str(image_path)), 120, 50, width=20, height=15, mask="auto")
    document.drawImage(ImageReader(str(image_path)), 180, 50, width=20, height=15, mask="auto")
    document.showPage()
    document.drawImage(ImageReader(str(image_path)), 40, 50, width=20, height=15, mask="auto")
    document.showPage()
    document.save()
    image_path.unlink()
    return path


def create_transformed_image_pdf(path):
    image_path = path.with_name("asymmetric.png")
    image = Image.new("RGB", (8, 8))
    colors = {
        "top_left": (255, 0, 0),
        "top_right": (0, 255, 0),
        "bottom_left": (0, 0, 255),
        "bottom_right": (255, 255, 0),
    }
    for y in range(8):
        for x in range(8):
            corner = ("top_" if y < 4 else "bottom_") + (
                "left" if x < 4 else "right"
            )
            image.putpixel((x, y), colors[corner])
    image.save(image_path)

    document = canvas.Canvas(str(path), pagesize=(300, 240))
    for page_number, transform in enumerate(("rotate90", "rotate180", "mirror"), 1):
        inner_name = f"inner{page_number}"
        outer_name = f"outer{page_number}"
        document.saveState()
        if transform == "rotate90":
            document.translate(70, 30)
            document.rotate(90)
        elif transform == "rotate180":
            document.translate(70, 70)
            document.rotate(180)
        else:
            document.translate(70, 30)
            document.scale(-1, 1)
        document.drawImage(
            ImageReader(str(image_path)),
            0,
            0,
            width=40,
            height=40,
        )
        document.restoreState()

        document.beginForm(inner_name, 0, 0, 40, 40)
        document.drawImage(
            ImageReader(str(image_path)),
            0,
            0,
            width=40,
            height=40,
        )
        document.endForm()
        document.beginForm(outer_name, 0, 0, 40, 40)
        document.doForm(inner_name)
        document.endForm()

        document.saveState()
        if transform == "rotate90":
            document.translate(190, 30)
            document.rotate(90)
        elif transform == "rotate180":
            document.translate(190, 70)
            document.rotate(180)
        else:
            document.translate(190, 30)
            document.scale(-1, 1)
        document.doForm(outer_name)
        document.restoreState()
        document.showPage()

    document.beginForm("scaled_inner", 0, 0, 40, 40)
    document.drawImage(
        ImageReader(str(image_path)),
        0,
        0,
        width=40,
        height=40,
    )
    document.endForm()
    document.beginForm("scaled_outer", 0, 0, 40, 40)
    document.doForm("scaled_inner")
    document.endForm()
    document.saveState()
    document.translate(30, 30)
    document.scale(0.1, 0.1)
    document.doForm("scaled_outer")
    document.restoreState()
    document.showPage()
    document.save()
    image_path.unlink()
    return path


def create_recipe(path, source="source.pdf", include_text=True):
    nodes = [
        {
            "id": "source",
            "type": "pdf_source",
            "type_version": 1,
            "name": "Source",
            "params": {"path": source, "sha256": None},
        },
        {
            "id": "extract_images",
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
    links = [
        {
            "from": {"node": "source", "port": "document"},
            "to": {"node": "extract_images", "port": "document"},
        },
        {
            "from": {"node": "extract_images", "port": "images"},
            "to": {"node": "gallery", "port": "images"},
        },
    ]
    if include_text:
        nodes.extend(
            [
                {
                    "id": "extract_text",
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
        )
        links.extend(
            [
                {
                    "from": {"node": "source", "port": "document"},
                    "to": {"node": "extract_text", "port": "document"},
                },
                {
                    "from": {"node": "extract_text", "port": "text"},
                    "to": {"node": "viewer", "port": "content"},
                },
            ]
        )
    path.write_text(
        json.dumps({"format_version": 1, "nodes": nodes, "links": links}),
        encoding="utf-8",
    )
    return path


def cli(*arguments, cwd=None):
    return subprocess.run(
        [sys.executable, "-m", "interact", *map(str, arguments)],
        cwd=cwd or ROOT,
        capture_output=True,
        check=False,
    )


def test_image_extraction_references_match_manifest_enumeration(tmp_path):
    pdf_path = create_image_pdf(tmp_path / "images.pdf")
    data = pdf_path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()

    images = extract_images.run({"data": data, "sha256": digest})
    manifest, _ = load_or_build_manifest(tmp_path / "home", digest, data)

    assert len(images) == len(manifest["images"]) == 4
    assert [image["index_on_page"] for image in images] == [1, 2, 3, 1]
    assert [image["page_number"] for image in images] == [1, 1, 1, 2]
    assert all(image["source_sha256"] == digest for image in images)
    assert all(image["pixel_size"] == {"width": 4, "height": 3} for image in images)
    assert all("data" not in image for image in images)


def test_zero_image_pdf_produces_an_empty_gallery(tmp_path):
    pdf_path = tmp_path / "empty.pdf"
    document = canvas.Canvas(str(pdf_path), pagesize=(300, 400))
    document.showPage()
    document.save()
    recipe = create_recipe(
        tmp_path / "empty.interact",
        source="empty.pdf",
        include_text=False,
    )

    result = cli("run", recipe)

    assert result.returncode == 0
    assert result.stdout == b"Gallery 'gallery': 0 image(s)\n"
    assert b"not pinned" in result.stderr
    assert set(tmp_path.iterdir()) == {pdf_path, recipe}


def test_scanned_pdf_text_failure_does_not_block_image_gallery(tmp_path):
    pdf_path = create_image_pdf(tmp_path / "scanned.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "scanned.interact",
        source="scanned.pdf",
        include_text=True,
    )
    before = pdf_path.read_bytes()
    files_before = set(tmp_path.iterdir())

    result = cli("run", recipe)

    assert result.returncode == 4
    assert b"PDF has no text layer" in result.stderr
    assert result.stdout.startswith(b"Gallery 'gallery': 4 image(s)\n")
    assert result.stdout.count(b"page 1, image") == 3
    assert b"page 2, image 1" in result.stdout
    assert pdf_path.read_bytes() == before
    assert set(tmp_path.iterdir()) == files_before

    out_dir = tmp_path / "exported"
    exported = cli("export", recipe, "--out", out_dir)

    assert exported.returncode == 4
    assert b"PDF has no text layer" in exported.stderr
    assert len(list(out_dir.glob("image-*.png"))) == 4
    assert not list(out_dir.glob("viewer-*.txt"))


def test_run_does_not_import_pillow_for_gallery_enumeration(tmp_path):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(tmp_path / "recipe.interact", include_text=False)
    code = (
        "import sys; from interact.cli import main; "
        "result = main(['run', sys.argv[1]]); "
        "assert 'PIL' not in sys.modules; raise SystemExit(result)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(recipe)],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert b"Traceback" not in result.stderr


def test_export_writes_text_and_transparent_images_deterministically(tmp_path):
    pdf_path = create_image_pdf(tmp_path / "source.pdf", transparent=True)
    recipe = create_recipe(tmp_path / "recipe.interact")
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"

    first = cli("export", recipe, "--out", first_dir)
    second = cli("export", recipe, "--out", second_dir)

    assert first.returncode == second.returncode == 0
    assert (first_dir / "viewer-001.txt").read_bytes() == b"image branch\n"
    first_images = sorted(first_dir.glob("image-*.png"))
    second_images = sorted(second_dir.glob("image-*.png"))
    assert len(first_images) == len(second_images) == 4
    assert [path.name for path in first_images] == [path.name for path in second_images]
    assert [path.read_bytes() for path in first_images] == [
        path.read_bytes() for path in second_images
    ]
    assert b"Explicitly closing <PdfBitmap>" not in first.stderr
    assert b"Explicitly closing <PdfBitmap>" not in second.stderr
    with Image.open(first_images[0]) as extracted:
        assert extracted.mode == "RGBA"
        minimum_alpha, maximum_alpha = extracted.getchannel("A").getextrema()
        assert minimum_alpha < 255
        assert maximum_alpha == 255
    assert pdf_path.exists()


def test_export_result_supports_markdown_extension_without_changing_text(tmp_path):
    result = {
        "viewer_items": [
            {"node_id": "first", "text": "first result"},
            {"node_id": "second", "text": "second result\n"},
        ],
        "galleries": [],
        "source_documents": {},
    }

    outputs = export_result(
        result,
        tmp_path / "markdown",
        text_extension=".md",
    )

    assert [path.name for path in outputs] == ["viewer-001.md", "viewer-002.md"]
    assert [path.read_text(encoding="utf-8") for path in outputs] == [
        "first result\n",
        "second result\n",
    ]


def test_parallel_export_is_byte_identical_with_one_and_four_workers(
    tmp_path,
    monkeypatch,
):
    create_image_pdf(tmp_path / "source.pdf", transparent=True)
    recipe = create_recipe(
        tmp_path / "recipe.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)

    monkeypatch.setattr(export_module.os, "cpu_count", lambda: 1)
    one_worker = export_result(result, tmp_path / "one-worker")
    monkeypatch.setattr(export_module.os, "cpu_count", lambda: 4)
    four_workers = export_result(result, tmp_path / "four-workers")

    assert [path.name for path in one_worker] == [
        path.name for path in four_workers
    ]
    assert [path.read_bytes() for path in one_worker] == [
        path.read_bytes() for path in four_workers
    ]


def test_thumbnails_fit_without_upscaling(tmp_path):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "recipe.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    references = result["galleries"][0]["images"]
    thumbnails = []

    assert render_thumbnails(
        references,
        result["source_documents"],
        lambda position, png: thumbnails.append((position, png)),
        max_size=2,
        cache_home=tmp_path / "cache",
    )

    assert [position for position, _ in thumbnails] == list(range(len(references)))
    for reference, (_, png_bytes) in zip(references, thumbnails):
        with Image.open(BytesIO(png_bytes)) as thumbnail:
            assert max(thumbnail.size) <= 2
            assert thumbnail.width <= reference["pixel_size"]["width"]
            assert thumbnail.height <= reference["pixel_size"]["height"]


def test_rotated_thumbnail_matches_export_orientation(tmp_path):
    create_transformed_image_pdf(tmp_path / "source.pdf")
    recipe = create_recipe(
        tmp_path / "rotated.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    references = result["galleries"][0]["images"]
    export_paths = export_result(result, tmp_path / "export")
    thumbnails = []

    assert render_thumbnails(
        references,
        result["source_documents"],
        lambda position, png: thumbnails.append((position, png)),
        max_size=8,
        cache_home=tmp_path / "cache",
    )

    assert [Image.open(path).convert("RGB").tobytes() for path in export_paths] == [
        Image.open(BytesIO(png)).convert("RGB").tobytes()
        for _, png in thumbnails
    ]


def test_warm_thumbnails_skip_pdfium_render(tmp_path, monkeypatch):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "images.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    references = result["galleries"][0]["images"]
    cache_home = tmp_path / "cache"
    original_render = export_module._render_pdf_image
    render_count = 0

    def count_render(*args, **kwargs):
        nonlocal render_count
        render_count += 1
        return original_render(*args, **kwargs)

    monkeypatch.setattr(export_module, "_render_pdf_image", count_render)
    cold = []
    warm = []

    assert render_thumbnails(
        references,
        result["source_documents"],
        lambda position, png: cold.append((position, png)),
        cache_home=cache_home,
    )
    cold_render_count = render_count
    assert cold_render_count == len(references)

    assert render_thumbnails(
        references,
        result["source_documents"],
        lambda position, png: warm.append((position, png)),
        cache_home=cache_home,
    )

    assert render_count == cold_render_count
    assert warm == cold


def test_thumbnail_cancellation_stops_after_callback_and_corrupt_entry_rebuilds(
    tmp_path,
    monkeypatch,
):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "images.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    references = result["galleries"][0]["images"]
    cache_home = tmp_path / "cache"
    first_bytes = []
    assert render_thumbnails(
        references[:1],
        result["source_documents"],
        lambda _position, png: first_bytes.append(png),
        cache_home=cache_home,
    )

    key = cache.thumbnail_key(references[0], 256)
    entry_path = cache._entry_path(cache_home, "thumb", key)
    assert entry_path is not None
    original_entry = entry_path.read_bytes()
    header, payload = original_entry.split(b"\n", 1)
    entry_path.write_bytes(header + b"\n" + payload[:-1] + bytes([payload[-1] ^ 1]))
    original_render = export_module._render_pdf_image
    rendered = 0

    def count_render(*args, **kwargs):
        nonlocal rendered
        rendered += 1
        return original_render(*args, **kwargs)

    monkeypatch.setattr(export_module, "_render_pdf_image", count_render)
    rebuilt = []
    assert render_thumbnails(
        references[:1],
        result["source_documents"],
        lambda _position, png: rebuilt.append(png),
        cache_home=cache_home,
    )
    assert rebuilt == first_bytes
    assert rendered == 1
    assert cache.read(cache_home, "thumb", key) == rebuilt[0]

    cancel = Event()
    delivered = []

    def cancel_after_first(position, png):
        delivered.append((position, png))
        cancel.set()

    assert not render_thumbnails(
        references,
        result["source_documents"],
        cancel_after_first,
        cache_home=cache_home,
        cancel=cancel,
    )
    assert len(delivered) == 1


def test_thumbnail_closes_pdf_handles_when_callback_fails(tmp_path, monkeypatch):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "images.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    original_close = export_module._close_pdf_sources
    closed_sources = []

    def track_close(opened_sources):
        original_close(opened_sources)
        closed_sources.append(tuple(opened_sources))

    def fail_callback(_position, _png):
        raise RuntimeError("thumbnail callback failed")

    monkeypatch.setattr(export_module, "_close_pdf_sources", track_close)

    with pytest.raises(RuntimeError, match="thumbnail callback failed"):
        render_thumbnails(
            result["galleries"][0]["images"],
            result["source_documents"],
            fail_callback,
            cache_home=tmp_path / "cache",
        )

    assert len(closed_sources) == 1
    assert len(closed_sources[0]) == 1


def test_export_cancelled_after_first_image_leaves_no_outputs_and_can_retry(
    tmp_path,
    monkeypatch,
):
    assert not issubclass(ExportCancelled, ExportProblem)
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "recipe.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    normal = export_result(
        result,
        tmp_path / "normal",
        cache_home=tmp_path / "normal-cache",
    )
    cancel = Event()
    original_render = export_module._render_pdf_image
    original_close = export_module._close_pdf_sources
    rendered = []
    closed_sources = []

    def cancel_after_first(reference, source_documents, opened_sources):
        image = original_render(reference, source_documents, opened_sources)
        rendered.append(reference)
        if len(rendered) == 1:
            cancel.set()
        return image

    def track_closed_sources(opened_sources):
        original_close(opened_sources)
        closed_sources.append(tuple(opened_sources))

    monkeypatch.setattr(export_module, "_render_pdf_image", cancel_after_first)
    monkeypatch.setattr(export_module, "_close_pdf_sources", track_closed_sources)
    cancelled_dir = tmp_path / "cancelled"

    with pytest.raises(ExportCancelled):
        export_result(
            result,
            cancelled_dir,
            cache_home=tmp_path / "cancel-cache",
            cancel=cancel,
        )

    assert len(rendered) == 1
    assert len(closed_sources) == 1
    assert len(closed_sources[0]) == 1
    assert list(cancelled_dir.iterdir()) == []
    assert not list(cancelled_dir.glob(".interact-export-*"))

    monkeypatch.setattr(export_module, "_render_pdf_image", original_render)
    retried = export_result(
        result,
        tmp_path / "retried",
        cache_home=tmp_path / "retry-cache",
    )

    assert [path.name for path in retried] == [path.name for path in normal]
    assert [path.read_bytes() for path in retried] == [
        path.read_bytes() for path in normal
    ]


def test_export_checks_cancellation_before_cached_image(tmp_path):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "recipe.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    cache_home = tmp_path / "cache"
    export_result(result, tmp_path / "warm", cache_home=cache_home)
    cancel = Event()
    cancel.set()
    cancelled_dir = tmp_path / "cancelled"

    with pytest.raises(ExportCancelled):
        export_result(
            result,
            cancelled_dir,
            cache_home=cache_home,
            cancel=cancel,
        )

    assert list(cancelled_dir.iterdir()) == []
    assert not list(cancelled_dir.glob(".interact-export-*"))


def test_export_checks_cancellation_before_commit(tmp_path, monkeypatch):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "recipe.interact",
        include_text=False,
    )
    result = run_graph(load_graph(recipe), recipe)
    cancel = Event()
    original_render = export_module._render_pdf_image
    rendered = 0

    def cancel_after_last_image(reference, source_documents, opened_sources):
        nonlocal rendered
        image = original_render(reference, source_documents, opened_sources)
        rendered += 1
        if rendered == 4:
            cancel.set()
        return image

    monkeypatch.setattr(
        export_module,
        "_render_pdf_image",
        cancel_after_last_image,
    )
    cancelled_dir = tmp_path / "cancelled"

    with pytest.raises(ExportCancelled):
        export_result(result, cancelled_dir, cancel=cancel)

    assert rendered == 4
    assert list(cancelled_dir.iterdir()) == []
    assert not list(cancelled_dir.glob(".interact-export-*"))


def test_parallel_worker_failure_returns_six_and_removes_staging(
    tmp_path,
    monkeypatch,
    capsys,
):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(
        tmp_path / "recipe.interact",
        include_text=False,
    )
    out_dir = tmp_path / "out"
    original_encode = export_module._encode_staged_image

    def fail_second_image(image, destination):
        if destination.name == "image-0002.png":
            image.close()
            raise OSError("simulated PNG write failure")
        original_encode(image, destination)

    monkeypatch.setattr(export_module, "_encode_staged_image", fail_second_image)

    exit_code = cli_main(["export", str(recipe), "--out", str(out_dir)])

    assert exit_code == 6
    assert "Cannot export PDF image" in capsys.readouterr().err
    assert list(out_dir.iterdir()) == []


def test_export_preserves_direct_and_form_image_transforms_and_scaled_resolution(
    tmp_path,
):
    create_transformed_image_pdf(tmp_path / "source.pdf")
    recipe = create_recipe(tmp_path / "recipe.interact", include_text=False)
    out_dir = tmp_path / "out"

    result = cli("export", recipe, "--out", out_dir)

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    images = sorted(out_dir.glob("image-*.png"))
    assert len(images) == 7
    original = Image.new("RGB", (8, 8))
    corner_colors = [
        (255, 0, 0),
        (0, 255, 0),
        (0, 0, 255),
        (255, 255, 0),
    ]
    for y in range(8):
        for x in range(8):
            original.putpixel(
                (x, y),
                corner_colors[(0 if y < 4 else 2) + (0 if x < 4 else 1)],
            )
    expected_orientations = [
        original.transpose(Image.Transpose.ROTATE_90),
        original.transpose(Image.Transpose.ROTATE_90),
        original.transpose(Image.Transpose.ROTATE_180),
        original.transpose(Image.Transpose.ROTATE_180),
        original.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
        original.transpose(Image.Transpose.FLIP_LEFT_RIGHT),
    ]
    sample_points = [(1, 1), (6, 1), (1, 6), (6, 6)]
    for path, expected in zip(images[:6], expected_orientations):
        with Image.open(path) as actual:
            actual.load()
            assert [
                actual.getpixel(point)[:3] for point in sample_points
            ] == [expected.getpixel(point) for point in sample_points]
    with Image.open(images[6]) as scaled:
        assert scaled.width >= 8
        assert scaled.height >= 8


def test_export_collision_writes_no_other_targets(tmp_path):
    create_image_pdf(tmp_path / "source.pdf")
    recipe = create_recipe(tmp_path / "recipe.interact")
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    existing = out_dir / "image-0002.png"
    existing.write_bytes(b"keep")

    result = cli("export", recipe, "--out", out_dir)

    assert result.returncode == 6
    assert b"Refusing to overwrite" in result.stderr
    assert existing.read_bytes() == b"keep"
    assert sorted(path.name for path in out_dir.iterdir()) == ["image-0002.png"]


def test_export_opens_each_source_pdf_once(tmp_path, monkeypatch):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(tmp_path / "recipe.interact", include_text=False)
    result = run_graph(load_graph(recipe), recipe)
    calls = 0
    original_pdf_document = pypdfium2.PdfDocument

    def counted_pdf_document(data):
        nonlocal calls
        calls += 1
        return original_pdf_document(data)

    monkeypatch.setattr(pypdfium2, "PdfDocument", counted_pdf_document)

    export_result(result, tmp_path / "out")

    assert calls == 1


def test_export_does_not_log_explicit_pdf_bitmap_close(tmp_path, caplog):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(tmp_path / "recipe.interact", include_text=False)
    result = run_graph(load_graph(recipe), recipe)

    with caplog.at_level("WARNING"):
        export_result(result, tmp_path / "out")

    assert "Explicitly closing <PdfBitmap>" not in caplog.text


def test_export_does_not_explicitly_close_foreign_bitmaps(tmp_path, monkeypatch, capsys):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(tmp_path / "recipe.interact", include_text=False)
    result = run_graph(load_graph(recipe), recipe)

    def reject_close(_bitmap):
        raise AssertionError("foreign bitmap must not be explicitly closed")

    monkeypatch.setattr(pypdfium2.PdfBitmap, "close", reject_close)

    export_result(result, tmp_path / "out")

    assert capsys.readouterr() == ("", "")


def test_export_stages_each_image_and_rolls_back_failed_move(tmp_path, monkeypatch):
    create_image_pdf(tmp_path / "source.pdf", with_text=False)
    recipe = create_recipe(tmp_path / "recipe.interact", include_text=False)
    result = run_graph(load_graph(recipe), recipe)
    out_dir = tmp_path / "out"
    original_get_bitmap = pypdfium2.PdfImage.get_bitmap
    render_calls = 0

    def inspect_staging(image, *args, **kwargs):
        nonlocal render_calls
        render_calls += 1
        if render_calls == 2:
            staging_dirs = [path for path in out_dir.iterdir() if path.is_dir()]
            assert len(staging_dirs) == 1
            assert not list(out_dir.glob("image-*.png"))
        return original_get_bitmap(image, *args, **kwargs)

    monkeypatch.setattr(pypdfium2.PdfImage, "get_bitmap", inspect_staging)
    original_link = os.link
    failed = False

    def fail_second_image(source, target):
        nonlocal failed
        if Path(target).parent == out_dir and Path(target).name == "image-0002.png" and not failed:
            failed = True
            raise OSError("simulated move failure")
        return original_link(source, target)

    monkeypatch.setattr(os, "link", fail_second_image)

    with pytest.raises(ExportProblem, match="Cannot commit export files"):
        export_result(result, out_dir)

    assert failed
    assert not list(out_dir.glob("image-*.png"))
    assert not [path for path in out_dir.iterdir() if path.is_dir()]


def test_run_graph_returns_image_refs_without_side_effects(tmp_path, capsys):
    pdf_path = create_image_pdf(tmp_path / "source.pdf")
    recipe = create_recipe(tmp_path / "recipe.interact")
    graph = load_graph(recipe)
    before = pdf_path.read_bytes()

    result = run_graph(graph, recipe)

    assert len(result["galleries"][0]["images"]) == 4
    assert result["viewer_texts"] == ["image branch"]
    assert capsys.readouterr() == ("", "")
    assert pdf_path.read_bytes() == before


def test_new_images_option_adds_and_runs_image_branch(tmp_path):
    pdf_path = create_image_pdf(tmp_path / "source.pdf", with_text=False)
    home = tmp_path / "home"
    imported = cli("import", pdf_path, "--home", home)
    assert imported.returncode == 0
    entry_id = imported.stdout.decode().strip()
    recipe = tmp_path / "library.interact"

    created = cli("new", entry_id, recipe, "--images", "--home", home)

    assert created.returncode == 0
    data = json.loads(recipe.read_text(encoding="utf-8"))
    assert [node["type"] for node in data["nodes"]] == [
        "library_source",
        "extract_text",
        "viewer",
        "extract_images",
        "gallery",
    ]
    assert cli("validate", recipe).returncode == 0
    result = cli("run", recipe, "--home", home)
    assert result.returncode == 4
    assert b"Gallery 'gallery': 4 image(s)" in result.stdout
