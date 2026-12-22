import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw
import pytest
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from interact.errors import NodeExecutionProblem
from interact.format import graph_from_data
from interact.nodes import extract_images, extract_text, group, pick
from interact.validate import validate_graph


ROOT = Path(__file__).resolve().parents[1]


def create_images_pdf(path):
    colors = [
        ((220, 30, 30), "circle"),
        ((30, 170, 60), "stripes"),
        ((30, 80, 220), "cross"),
        ((240, 180, 20), "diamond"),
    ]
    image_paths = []
    for index, (color, shape) in enumerate(colors):
        image_path = path.with_name(f"image-{index}.png")
        image = Image.new("RGB", (48, 48), color)
        draw = ImageDraw.Draw(image)
        if shape == "circle":
            draw.ellipse((12, 12, 36, 36), fill="white")
        elif shape == "stripes":
            for offset in range(-48, 96, 12):
                draw.line((offset, 0, offset + 48, 48), fill="black", width=4)
        elif shape == "cross":
            draw.rectangle((20, 5, 28, 43), fill="white")
            draw.rectangle((5, 20, 43, 28), fill="white")
        else:
            draw.polygon(((24, 4), (44, 24), (24, 44), (4, 24)), fill="white")
        image.save(image_path)
        image_paths.append(image_path)

    document = canvas.Canvas(str(path), pagesize=(300, 300))
    for index, image_path in enumerate(image_paths):
        x = 25 + (index % 2) * 140
        y = 160 - (index // 2) * 125
        document.drawImage(
            ImageReader(str(image_path)),
            x,
            y,
            width=80,
            height=80,
        )
    document.showPage()
    document.save()
    for image_path in image_paths:
        image_path.unlink()
    return path


def create_text_pdf(path, text):
    document = canvas.Canvas(str(path), pagesize=(300, 400))
    document.drawString(40, 350, text)
    document.showPage()
    document.save()
    return path


def image_graph_data(source="images.pdf", items=None, order=None, group_text=False):
    nodes = [
        {
            "id": "source",
            "type": "pdf_source",
            "type_version": 1,
            "name": "Source",
            "params": {"path": source, "sha256": None},
        },
        {
            "id": "scan",
            "type": "extract_images",
            "type_version": 1,
            "name": "Scan images",
            "params": {},
        },
        {
            "id": "pick",
            "type": "pick",
            "type_version": 1,
            "name": "Pick",
            "params": {"items": [4, 2] if items is None else items},
        },
        {
            "id": "group",
            "type": "group",
            "type_version": 1,
            "name": "Group",
            "params": {} if order is None else {"order": order},
        },
        {
            "id": "group_images",
            "type": "extract_images",
            "type_version": 1,
            "name": "Read group",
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
            "to": {"node": "scan", "port": "document"},
        },
        {
            "from": {"node": "scan", "port": "images"},
            "to": {"node": "pick", "port": "images"},
        },
        {
            "from": {"node": "pick", "port": "images"},
            "to": {"node": "group", "port": "images"},
        },
        {
            "from": {"node": "group", "port": "document"},
            "to": {"node": "group_images", "port": "document"},
        },
        {
            "from": {"node": "group_images", "port": "images"},
            "to": {"node": "gallery", "port": "images"},
        },
    ]
    if group_text:
        nodes.extend(
            [
                {
                    "id": "group_text",
                    "type": "extract_text",
                    "type_version": 1,
                    "name": "Read group text",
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
                    "from": {"node": "group", "port": "document"},
                    "to": {"node": "group_text", "port": "document"},
                },
                {
                    "from": {"node": "group_text", "port": "text"},
                    "to": {"node": "viewer", "port": "content"},
                },
            ]
        )
    return {"format_version": 1, "nodes": nodes, "links": links}


def save_recipe(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def cli(*arguments):
    return subprocess.run(
        [sys.executable, "-m", "interact", *map(str, arguments)],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )


def merge_graph_data(first="first.pdf", second="second.pdf", separator=None):
    nodes = []
    links = []
    for node_id, source in (("first", first), ("second", second)):
        nodes.extend(
            [
                {
                    "id": f"source_{node_id}",
                    "type": "pdf_source",
                    "type_version": 1,
                    "name": node_id,
                    "params": {"path": source, "sha256": None},
                },
                {
                    "id": f"text_{node_id}",
                    "type": "extract_text",
                    "type_version": 1,
                    "name": f"Text {node_id}",
                    "params": {},
                },
            ]
        )
        links.append(
            {
                "from": {"node": f"source_{node_id}", "port": "document"},
                "to": {"node": f"text_{node_id}", "port": "document"},
            }
        )
    merge_params = {} if separator is None else {"separator": separator}
    nodes.extend(
        [
            {
                "id": "merge",
                "type": "merge",
                "type_version": 1,
                "name": "Merge",
                "params": merge_params,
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
                "from": {"node": "text_second", "port": "text"},
                "to": {"node": "merge", "port": "texts"},
            },
            {
                "from": {"node": "text_first", "port": "text"},
                "to": {"node": "merge", "port": "texts"},
            },
            {
                "from": {"node": "merge", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
        ]
    )
    return {"format_version": 1, "nodes": nodes, "links": links}


def test_pick_and_group_preserve_requested_image_order_and_export(tmp_path):
    pdf_path = create_images_pdf(tmp_path / "images.pdf")
    data = image_graph_data(order=[2, 1])
    recipe = save_recipe(tmp_path / "pick-group.interact", data)

    run_result = cli("run", recipe)

    assert run_result.returncode == 0
    assert b"Gallery 'gallery': 2 image(s)" in run_result.stdout
    assert b"page 1, image 2" in run_result.stdout
    assert b"page 1, image 4" in run_result.stdout
    export_dir = tmp_path / "exported"
    exported = cli("export", recipe, "--out", export_dir)
    assert exported.returncode == 0
    assert sorted(path.name for path in export_dir.glob("image-*.png")) == [
        "image-0001.png",
        "image-0002.png",
    ]
    assert pdf_path.exists()


def test_grouped_document_reextracts_images_in_group_order(tmp_path):
    create_images_pdf(tmp_path / "images.pdf")
    graph_data = image_graph_data(order=[2, 1])
    graph = graph_from_data(graph_data)
    assert validate_graph(graph) == []

    result = cli("run", save_recipe(tmp_path / "recipe.interact", graph_data))

    assert result.returncode == 0
    assert result.stdout.count(b"page 1, image") == 2


def test_grouped_document_has_no_text_layer_and_image_branch_still_runs(tmp_path):
    create_images_pdf(tmp_path / "images.pdf")
    recipe = save_recipe(
        tmp_path / "group-text.interact",
        image_graph_data(order=[2, 1], group_text=True),
    )

    result = cli("run", recipe)

    assert result.returncode == 4
    assert b"PDF has no text layer" in result.stderr
    assert b"Gallery 'gallery': 2 image(s)" in result.stdout


def test_pick_index_out_of_range_is_runtime_exit_seven(tmp_path):
    create_images_pdf(tmp_path / "images.pdf")
    recipe = save_recipe(
        tmp_path / "out-of-range.interact",
        image_graph_data(items=[5]),
    )

    result = cli("run", recipe)

    assert result.returncode == 7
    assert b"node 'pick'" in result.stderr
    assert b"image index 5 is out of range for 4 image(s)" in result.stderr
    assert b"Traceback" not in result.stderr


def test_group_order_length_and_range_fail_at_runtime_with_exit_seven(tmp_path):
    create_images_pdf(tmp_path / "images.pdf")
    length_recipe = save_recipe(
        tmp_path / "bad-length.interact",
        image_graph_data(order=[1]),
    )
    range_recipe = save_recipe(
        tmp_path / "bad-range.interact",
        image_graph_data(order=[1, 3]),
    )

    length_result = cli("run", length_recipe)
    range_result = cli("run", range_recipe)

    assert length_result.returncode == range_result.returncode == 7
    assert b"image order has 1 item(s), expected 2" in length_result.stderr
    assert b"permutation" in range_result.stderr
    assert b"Traceback" not in length_result.stderr + range_result.stderr


def test_pick_and_group_parameter_types_are_validated(tmp_path):
    create_images_pdf(tmp_path / "images.pdf")
    cases = [
        ({"items": []}, "non-empty list"),
        ({"items": [1, 1]}, "unique"),
        ({"items": [True]}, "positive 1-based integers"),
        ({"items": "1"}, "must be list"),
        ({"items": [0]}, "positive 1-based integers"),
    ]
    for index, (params, expected) in enumerate(cases):
        data = image_graph_data()
        next(node for node in data["nodes"] if node["type"] == "pick")["params"] = params
        errors = validate_graph(graph_from_data(data))
        assert any(expected in error for error in errors), (index, errors)

    bad_order = image_graph_data(order=[1, 1])
    errors = validate_graph(graph_from_data(bad_order))
    assert any("order" in error and "unique" in error for error in errors)


def test_merge_uses_recipe_link_order_and_custom_separator(tmp_path):
    create_text_pdf(tmp_path / "first.pdf", "first")
    create_text_pdf(tmp_path / "second.pdf", "second")
    default_recipe = save_recipe(
        tmp_path / "default-merge.interact",
        merge_graph_data(),
    )
    custom_recipe = save_recipe(
        tmp_path / "custom-merge.interact",
        merge_graph_data(separator=" | "),
    )

    default_result = cli("run", default_recipe)
    custom_result = cli("run", custom_recipe)

    assert default_result.returncode == custom_result.returncode == 0
    assert default_result.stdout == b"second\n\nfirst\n"
    assert custom_result.stdout == b"second | first\n"


def test_merge_many_input_requires_one_link_and_keeps_default_one_input_rule():
    many_graph = merge_graph_data()
    assert validate_graph(graph_from_data(many_graph)) == []
    many_graph["links"] = [
        link
        for link in many_graph["links"]
        if link["to"] != {"node": "merge", "port": "texts"}
    ]
    errors = validate_graph(graph_from_data(many_graph))
    assert any("requires at least one link" in error for error in errors)

    one_graph = merge_graph_data()
    one_graph["nodes"] = [
        node for node in one_graph["nodes"] if node["id"] != "merge"
    ]
    one_graph["links"] = [
        link
        for link in one_graph["links"]
        if link["to"] != {"node": "viewer", "port": "content"}
    ]
    one_graph["links"].extend(
        [
            {
                "from": {"node": "text_first", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
            {
                "from": {"node": "text_second", "port": "text"},
                "to": {"node": "viewer", "port": "content"},
            },
        ]
    )
    errors = validate_graph(graph_from_data(one_graph))
    assert any("input port 'content' has multiple links" in error for error in errors)


def test_merge_separator_type_is_validated():
    graph_data = merge_graph_data(separator=5)

    errors = validate_graph(graph_from_data(graph_data))

    assert any("param 'separator' must be str" in error for error in errors)


def test_merge_is_blocked_when_any_upstream_text_node_fails(tmp_path):
    create_text_pdf(tmp_path / "first.pdf", "available text")
    empty_pdf = tmp_path / "second.pdf"
    document = canvas.Canvas(str(empty_pdf), pagesize=(300, 400))
    document.showPage()
    document.save()
    recipe = save_recipe(
        tmp_path / "blocked-merge.interact",
        merge_graph_data(),
    )

    result = cli("run", recipe)

    assert result.returncode == 4
    assert result.stdout == b""
    assert b"PDF has no text layer" in result.stderr


def test_pick_and_group_modules_keep_reference_objects_in_order():
    refs = [
        {"index": 1},
        {"index": 2},
        {"index": 3},
    ]

    picked = pick.run(refs, [3, 1])
    grouped = group.run(picked, order=[2, 1])

    assert grouped["kind"] == "image_group"
    assert grouped["images"] == [refs[0], refs[2]]
    assert extract_images.run(grouped) == [refs[0], refs[2]]
    assert extract_text.run(grouped)["has_text"] is False


def test_group_wrong_order_length_raises_runtime_node_error():
    with pytest.raises(NodeExecutionProblem, match="expected 3"):
        group.run([{}, {}, {}], order=[1, 2])


def test_example_recipes_validate_and_run(tmp_path):
    for recipe_path in (
        ROOT / "examples" / "pick_group.interact",
        ROOT / "examples" / "merge.interact",
    ):
        assert cli("validate", recipe_path).returncode == 0
    picked = cli("run", ROOT / "examples" / "pick_group.interact")
    merged = cli("run", ROOT / "examples" / "merge.interact")
    assert picked.returncode == 0
    assert b"Gallery 'gallery': 2 image(s)" in picked.stdout
    assert merged.returncode == 0
    assert merged.stdout.count(b"Interact sample - page 1") == 2
