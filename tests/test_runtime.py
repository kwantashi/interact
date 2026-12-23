import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pypdfium2
import pytest
from reportlab.pdfgen import canvas

from interact.engine import run_graph
from interact.format import graph_from_data, load_graph
from interact.nodes import extract_text


ROOT = Path(__file__).resolve().parents[1]


def create_pdf(path, pages, encrypt=None):
    document = canvas.Canvas(str(path), pagesize=(612, 792), encrypt=encrypt)
    for page_text in pages:
        if page_text:
            for line_number, line in enumerate(page_text.splitlines()):
                document.drawString(72, 720 - 18 * line_number, line)
        document.showPage()
    document.save()
    return path


def create_recipe(path, source="source.pdf", sha256=None):
    data = {
        "format_version": 1,
        "nodes": [
            {
                "id": "source",
                "type": "pdf_source",
                "type_version": 1,
                "name": "Source",
                "params": {"path": source, "sha256": sha256},
            },
            {
                "id": "extract",
                "type": "extract_text",
                "type_version": 1,
                "name": "Extract",
                "params": {},
            },
            {
                "id": "viewer",
                "type": "viewer",
                "type_version": 1,
                "name": "Viewer",
                "params": {},
            },
        ],
        "links": [
            {
                "from": {"node": "source", "port": "document"},
                "to": {"node": "extract", "port": "document"},
            },
            {
                "from": {"node": "extract", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
        ],
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def omit_source_sha256(recipe):
    data = json.loads(recipe.read_text(encoding="utf-8"))
    del data["nodes"][0]["params"]["sha256"]
    recipe.write_text(json.dumps(data), encoding="utf-8")
    return recipe


def cli(*arguments, cwd=None):
    return subprocess.run(
        [sys.executable, "-m", "interact", *map(str, arguments)],
        cwd=cwd,
        capture_output=True,
        check=False,
    )


def test_run_sample_prints_pages_in_order_as_utf8():
    result = cli("run", ROOT / "examples" / "valid.interact")
    assert result.returncode == 0
    assert result.stdout == (
        b"Interact sample - page 1\nInteract sample - page 2\n"
    )
    assert b"not pinned" in result.stderr


def test_run_with_omitted_sha256_warns_and_continues(tmp_path):
    create_pdf(tmp_path / "source.pdf", ["without pin"])
    recipe = omit_source_sha256(create_recipe(tmp_path / "recipe.interact"))

    result = cli("run", recipe)

    assert result.returncode == 0
    assert result.stdout == b"without pin\n"
    assert b"not pinned" in result.stderr


def test_pin_adds_omitted_sha256(tmp_path):
    source = create_pdf(tmp_path / "source.pdf", ["pin me"])
    recipe = omit_source_sha256(create_recipe(tmp_path / "recipe.interact"))

    result = cli("pin", recipe)

    assert result.returncode == 0
    params = json.loads(recipe.read_text(encoding="utf-8"))["nodes"][0]["params"]
    assert params["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()


def test_run_is_repeatable_read_only_and_resolves_paths_from_recipe(tmp_path):
    source = create_pdf(tmp_path / "source.pdf", ["caf\u00e9 first", "second"])
    recipe = create_recipe(tmp_path / "recipe.interact")
    source_before = source.read_bytes()
    recipe_before = recipe.read_bytes()
    files_before = {path.name for path in tmp_path.iterdir()}

    first = cli("run", recipe, cwd=tmp_path.parent)
    second = cli("run", recipe, cwd=tmp_path.parent)

    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    assert first.stderr == second.stderr
    assert first.stdout.decode("utf-8") == "caf\u00e9 first\nsecond\n"
    assert source.read_bytes() == source_before
    assert recipe.read_bytes() == recipe_before
    assert {path.name for path in tmp_path.iterdir()} == files_before


def test_timing_is_reported_per_node_on_stderr(tmp_path):
    create_pdf(tmp_path / "source.pdf", ["timed"])
    recipe = create_recipe(tmp_path / "recipe.interact")

    result = cli("run", recipe, "--timing")

    assert result.returncode == 0
    assert result.stdout == b"timed\n"
    timing_output = result.stderr.decode("utf-8")
    for node_id in ("source", "extract", "viewer"):
        assert re.search(rf"{node_id}: \d+\.\d{{3}} ms", timing_output)


def test_pin_stores_digest_atomically_and_run_accepts_it(tmp_path):
    source = create_pdf(tmp_path / "source.pdf", ["pinned"])
    recipe = create_recipe(tmp_path / "recipe.interact")
    recipe_data = json.loads(recipe.read_text(encoding="utf-8"))
    recipe_data["ui"] = {"nodes": {"source": {"pos": [90, 140]}}}
    recipe.write_text(json.dumps(recipe_data), encoding="utf-8")
    source_before = source.read_bytes()

    result = cli("pin", recipe)

    assert result.returncode == 0
    saved = json.loads(recipe.read_text(encoding="utf-8"))
    assert saved["nodes"][0]["params"]["sha256"] == hashlib.sha256(
        source_before
    ).hexdigest()
    assert saved["ui"] == recipe_data["ui"]
    assert source.read_bytes() == source_before
    assert {path.name for path in tmp_path.iterdir()} == {
        "source.pdf",
        "recipe.interact",
    }

    run_result = cli("run", recipe)
    assert run_result.returncode == 0
    assert run_result.stdout == b"pinned\n"
    assert b"not pinned" not in run_result.stderr


def test_run_result_and_text_cache_ignore_ui_positions(tmp_path, monkeypatch):
    create_pdf(tmp_path / "source.pdf", ["layout does not affect output"])
    recipe = create_recipe(tmp_path / "recipe.interact")
    recipe_data = json.loads(recipe.read_text(encoding="utf-8"))
    graph_without_ui = graph_from_data(recipe_data)
    recipe_data["ui"] = {"nodes": {"source": {"pos": [100, 200]}}}
    graph_with_ui = graph_from_data(recipe_data)
    home = tmp_path / "home"

    ticks = iter(range(100))
    monkeypatch.setattr("interact.engine.perf_counter", lambda: next(ticks))
    result_without_ui = run_graph(graph_without_ui, recipe, library_home=home)
    result_with_ui = run_graph(graph_with_ui, recipe, library_home=home)

    assert result_with_ui == result_without_ui
    assert len(list((home / "cache" / "results" / "text").glob("*.entry"))) == 1


def test_pin_can_update_a_stale_digest(tmp_path):
    create_pdf(tmp_path / "source.pdf", ["changed"])
    recipe = create_recipe(tmp_path / "recipe.interact", sha256="stale")

    result = cli("pin", recipe)

    assert result.returncode == 0
    assert json.loads(recipe.read_text(encoding="utf-8"))["nodes"][0]["params"][
        "sha256"
    ] == hashlib.sha256((tmp_path / "source.pdf").read_bytes()).hexdigest()


def test_hash_mismatch_stops_run_with_source_exit_code(tmp_path):
    source = create_pdf(tmp_path / "source.pdf", ["changed"])
    source_before = source.read_bytes()
    recipe = create_recipe(tmp_path / "recipe.interact", sha256="0" * 64)

    result = cli("run", recipe)

    assert result.returncode == 3
    assert result.stdout == b""
    assert b"Source changed" in result.stderr
    assert source.read_bytes() == source_before


def test_missing_source_has_source_exit_code(tmp_path):
    recipe = create_recipe(tmp_path / "recipe.interact", source="missing.pdf")

    result = cli("run", recipe)

    assert result.returncode == 3
    assert b"Cannot read PDF source" in result.stderr
    assert b"Traceback" not in result.stderr


def test_invalid_source_path_has_source_exit_code(tmp_path):
    recipe = create_recipe(tmp_path / "recipe.interact", source="\0invalid.pdf")

    result = cli("run", recipe)

    assert result.returncode == 3
    assert b"Cannot read PDF source" in result.stderr
    assert b"Traceback" not in result.stderr


def test_non_pdf_source_has_source_exit_code(tmp_path):
    (tmp_path / "source.pdf").write_bytes(b"not a PDF")
    recipe = create_recipe(tmp_path / "recipe.interact")

    result = cli("run", recipe)

    assert result.returncode == 3
    assert b"not a readable PDF" in result.stderr
    assert b"Traceback" not in result.stderr


def test_encrypted_pdf_has_source_exit_code(tmp_path):
    create_pdf(tmp_path / "source.pdf", ["secret"], encrypt="password")
    recipe = create_recipe(tmp_path / "recipe.interact")

    result = cli("run", recipe)

    assert result.returncode == 3
    assert b"encrypted or requires a password" in result.stderr
    assert b"Traceback" not in result.stderr


def test_no_text_layer_has_exit_code_four(tmp_path):
    create_pdf(tmp_path / "source.pdf", ["", ""])
    recipe = create_recipe(tmp_path / "recipe.interact")

    result = cli("run", recipe)

    assert result.returncode == 4
    assert result.stdout == b""
    assert b"PDF has no text layer" in result.stderr
    assert b"not pinned" in result.stderr


def test_empty_pages_are_warned_and_other_pages_keep_order(tmp_path):
    create_pdf(tmp_path / "source.pdf", ["first", "", "third"])
    recipe = create_recipe(tmp_path / "recipe.interact")

    result = cli("run", recipe)

    assert result.returncode == 0
    assert result.stdout == b"first\nthird\n"
    assert b"pages with no text: 2" in result.stderr


def test_source_is_read_once_and_extraction_uses_the_returned_bytes(
    tmp_path, monkeypatch, capsys
):
    source = create_pdf(tmp_path / "source.pdf", ["once"]).resolve()
    recipe = create_recipe(tmp_path / "recipe.interact")
    graph = load_graph(recipe)
    original_read_bytes = Path.read_bytes
    reads = []

    def counted_read_bytes(path):
        if path.resolve() == source:
            reads.append(path)
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counted_read_bytes)

    result = run_graph(graph, recipe)

    assert reads == [source]
    assert result["viewer_texts"] == ["once"]
    assert capsys.readouterr() == ("", "")


def test_all_pdfium_handles_are_closed(tmp_path, monkeypatch):
    states = {"document": False, "page": False, "text_page": False}

    class FakeTextPage:
        def get_text_range(self):
            return "text\r\n"

        def close(self):
            states["text_page"] = True

    class FakePage:
        def get_textpage(self):
            return FakeTextPage()

        def close(self):
            states["page"] = True

    class FakeDocument:
        def __len__(self):
            return 1

        def __getitem__(self, index):
            assert index == 0
            return FakePage()

        def close(self):
            states["document"] = True

    monkeypatch.setattr(pypdfium2, "PdfDocument", lambda _data: FakeDocument())

    result = extract_text.run({"data": b"pdf bytes"})

    assert result["text"] == "text"
    assert states == {"document": True, "page": True, "text_page": True}


def test_validate_does_not_import_pypdfium2():
    code = (
        "import sys; from interact.cli import main; "
        "result = main(['validate', sys.argv[1]]); "
        "assert 'pypdfium2' not in sys.modules; raise SystemExit(result)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code, str(ROOT / "examples" / "valid.interact")],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.decode("utf-8").splitlines() == ["OK"]


@pytest.mark.parametrize(
    "contents",
    [
        "[" * 5000 + "0" + "]" * 5000,
        '{"format_version":1,"nodes":[],"links":[],"value":' + "9" * 6000 + "}",
    ],
    ids=("deep-nesting", "huge-integer"),
)
def test_extreme_json_input_returns_recipe_error_without_traceback(
    tmp_path, contents
):
    recipe = tmp_path / "extreme.interact"
    recipe.write_text(contents, encoding="utf-8")

    result = cli("validate", recipe)

    assert result.returncode == 2
    assert b"Traceback" not in result.stderr


def test_invalid_graph_is_rejected_before_source_processing():
    result = cli("run", ROOT / "examples" / "wrong_type.interact")

    assert result.returncode == 1
    assert b"socket type mismatch" in result.stderr


def test_pin_missing_source_has_source_exit_code(tmp_path):
    recipe = create_recipe(tmp_path / "recipe.interact", source="missing.pdf")

    result = cli("pin", recipe)

    assert result.returncode == 3
    assert b"Cannot read PDF source" in result.stderr
    assert b"Traceback" not in result.stderr
