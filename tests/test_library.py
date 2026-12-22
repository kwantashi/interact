import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

from PIL import Image
import pytest
from reportlab.pdfgen import canvas

from interact.errors import LibraryProblem
from interact import library
from interact.manifest import MANIFEST_VERSION


ROOT = Path(__file__).resolve().parents[1]


def create_pdf(path, text="library text"):
    document = canvas.Canvas(str(path), pagesize=(300, 400))
    document.drawString(40, 350, text)
    document.showPage()
    document.save()
    return path


def create_image_pdf(path):
    image_path = path.with_name("pixel.png")
    Image.new("RGB", (3, 5), (10, 20, 30)).save(image_path)
    document = canvas.Canvas(str(path), pagesize=(300, 400))
    document.drawString(20, 360, "Private manifest text")
    document.beginForm("inner", 0, 0, 50, 50)
    document.drawImage(str(image_path), 2, 4, width=30, height=40)
    document.endForm()
    document.beginForm("outer", 0, 0, 100, 100)
    document.saveState()
    document.translate(10, 20)
    document.doForm("inner")
    document.restoreState()
    document.endForm()
    document.saveState()
    document.translate(50, 70)
    document.doForm("outer")
    document.restoreState()
    document.drawImage(str(image_path), 180, 50, width=20, height=10)
    document.showPage()
    document.drawString(20, 360, "Second page")
    document.showPage()
    document.save()
    image_path.unlink()
    return path


def invoke(*arguments, home=None, global_home=False, env=None):
    command = [sys.executable, "-m", "interact"]
    if home is not None and global_home:
        command.extend(["--home", str(home)])
    command.extend(map(str, arguments))
    if home is not None and not global_home:
        command.extend(["--home", str(home)])
    return subprocess.run(
        command,
        cwd=ROOT,
        env=env,
        capture_output=True,
        check=False,
    )


def import_entry(source, home):
    result = invoke("import", source, home=home)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    return result.stdout.decode("utf-8").strip()


def read_index(home):
    return json.loads((home / "library" / "index.json").read_text(encoding="utf-8"))


def entry_copy(home, entry):
    return home / "library" / "files" / entry["id"] / entry["filename"]


def manifest_file(home, sha256):
    return home / "cache" / "manifests" / f"v{MANIFEST_VERSION}-{sha256}.json"


def make_library_recipe(path, entry_id, sha256):
    data = {
        "format_version": 1,
        "nodes": [
            {
                "id": "source",
                "type": "library_source",
                "type_version": 1,
                "name": "Library source",
                "params": {"entry_id": entry_id, "sha256": sha256},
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


def test_import_copies_pdf_and_builds_metadata_manifest(tmp_path):
    source = create_image_pdf(tmp_path / "illustrated.pdf")
    home = tmp_path / "home"
    original = source.read_bytes()

    entry_id = import_entry(source, home)

    assert str(uuid.UUID(entry_id)) == entry_id
    assert uuid.UUID(entry_id).version == 4
    entry = read_index(home)["entries"][0]
    digest = hashlib.sha256(original).hexdigest()
    assert entry == {
        "id": entry_id,
        "origin_path": str(source.resolve()),
        "baseline_sha256": digest,
        "last_seen_origin_sha256": digest,
        "pending_change_state": "unchanged",
        "filename": "illustrated.pdf",
    }
    assert entry_copy(home, entry).read_bytes() == original
    assert source.read_bytes() == original

    manifest_path = manifest_file(home, digest)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == MANIFEST_VERSION
    assert manifest["content_sha256"] == digest
    assert manifest["page_count"] == 2
    assert manifest["pages"] == [
        {"page_number": 1, "has_text": True},
        {"page_number": 2, "has_text": True},
    ]
    assert len(manifest["images"]) == 2
    assert all(image["page_number"] == 1 for image in manifest["images"])
    nested = next(
        image
        for image in manifest["images"]
        if image["position"]["left"] == pytest.approx(62)
    )
    assert nested["position"] == {
        "left": pytest.approx(62),
        "bottom": pytest.approx(94),
        "right": pytest.approx(92),
        "top": pytest.approx(134),
    }
    assert nested["pixel_size"] == {"width": 3, "height": 5}
    assert all("text" not in page for page in manifest["pages"])
    assert all("data" not in image for image in manifest["images"])
    assert b"Private manifest text" not in manifest_path.read_bytes()


def test_reimport_same_origin_is_a_no_op_even_if_origin_changed(tmp_path):
    source = create_pdf(tmp_path / "original.pdf")
    home = tmp_path / "home"
    entry_id = import_entry(source, home)
    entry = read_index(home)["entries"][0]
    digest = entry["baseline_sha256"]
    index_before = (home / "library" / "index.json").read_bytes()
    copy_before = entry_copy(home, entry).read_bytes()
    manifest_before = manifest_file(home, digest).read_bytes()
    source.write_bytes(b"changed after original import")

    result = invoke("import", source, home=home)

    assert result.returncode == 0
    assert result.stdout.decode("utf-8").strip() == entry_id
    assert (home / "library" / "index.json").read_bytes() == index_before
    assert entry_copy(home, entry).read_bytes() == copy_before
    assert manifest_file(home, digest).read_bytes() == manifest_before
    assert source.read_bytes() == b"changed after original import"
    assert sorted(path.name for path in (home / "library" / "files").iterdir()) == [
        entry_id
    ]


def test_list_empty_and_populated_library(tmp_path):
    home = tmp_path / "home"
    empty = invoke("list", home=home)
    assert empty.returncode == 0
    assert empty.stdout.decode("utf-8").strip() == "No library entries"
    assert not (home / "library" / "index.json").exists()

    source = create_pdf(tmp_path / "file.pdf")
    entry_id = import_entry(source, home)
    listed = invoke("list", home=home)
    assert listed.returncode == 0
    assert json.loads(listed.stdout)[0]["id"] == entry_id


def test_info_returns_entry_and_manifest_and_rebuilds_corrupt_cache_silently(
    tmp_path,
):
    source = create_pdf(tmp_path / "info.pdf", text="must not be cached")
    home = tmp_path / "home"
    entry_id = import_entry(source, home)
    entry = read_index(home)["entries"][0]
    cache_path = manifest_file(home, entry["baseline_sha256"])
    cache_path.write_text("{corrupt", encoding="utf-8")

    result = invoke("info", entry_id, home=home)

    assert result.returncode == 0
    assert result.stderr == b""
    info = json.loads(result.stdout)
    assert info["entry"]["id"] == entry_id
    assert info["manifest"]["content_sha256"] == entry["baseline_sha256"]
    assert info["manifest"]["pages"] == [{"page_number": 1, "has_text": True}]
    assert "must not be cached" not in result.stdout.decode("utf-8")
    assert json.loads(cache_path.read_text(encoding="utf-8"))["page_count"] == 1

    cache_path.unlink()
    rebuilt = invoke("info", entry_id, home=home)
    assert rebuilt.returncode == 0
    assert rebuilt.stderr == b""
    assert cache_path.exists()


def test_status_records_unchanged_changed_and_missing_without_rebasing(tmp_path):
    source = create_pdf(tmp_path / "tracked.pdf", text="baseline")
    home = tmp_path / "home"
    entry_id = import_entry(source, home)
    original_data = source.read_bytes()
    baseline = hashlib.sha256(original_data).hexdigest()

    unchanged = invoke("status", home=home)
    assert unchanged.returncode == 0
    assert f"{entry_id}\tunchanged\ttracked.pdf".encode() in unchanged.stdout

    changed_data = b"different origin bytes"
    source.write_bytes(changed_data)
    changed = invoke("status", home=home)
    assert changed.returncode == 0
    assert f"{entry_id}\tchanged\ttracked.pdf".encode() in changed.stdout
    entry = read_index(home)["entries"][0]
    assert entry["baseline_sha256"] == baseline
    assert entry["last_seen_origin_sha256"] == hashlib.sha256(changed_data).hexdigest()
    assert entry["pending_change_state"] == "changed"
    assert entry_copy(home, entry).read_bytes() == original_data

    source.unlink()
    missing = invoke("status", home=home)
    assert missing.returncode == 0
    assert f"{entry_id}\tmissing\ttracked.pdf".encode() in missing.stdout
    entry = read_index(home)["entries"][0]
    assert entry["baseline_sha256"] == baseline
    assert entry["last_seen_origin_sha256"] == hashlib.sha256(changed_data).hexdigest()
    assert entry["pending_change_state"] == "missing"

    source.write_bytes(original_data)
    restored = invoke("status", home=home)
    assert restored.returncode == 0
    assert f"{entry_id}\tunchanged\ttracked.pdf".encode() in restored.stdout
    entry = read_index(home)["entries"][0]
    assert entry["baseline_sha256"] == baseline
    assert entry["last_seen_origin_sha256"] == baseline


def test_status_reports_unreadable_origin_and_continues_to_other_entries(tmp_path):
    unreadable_source = create_pdf(tmp_path / "unreadable.pdf")
    readable_source = create_pdf(tmp_path / "readable.pdf")
    home = tmp_path / "home"
    unreadable_id = import_entry(unreadable_source, home)
    readable_id = import_entry(readable_source, home)
    before = read_index(home)

    unreadable_source.unlink()
    unreadable_source.mkdir()

    result = invoke("status", home=home)

    assert result.returncode == 0
    assert f"{unreadable_id}\tunreadable\tunreadable.pdf".encode() in result.stdout
    assert f"{readable_id}\tunchanged\treadable.pdf".encode() in result.stdout
    after = read_index(home)
    before_unreadable = next(
        entry for entry in before["entries"] if entry["id"] == unreadable_id
    )
    after_unreadable = next(
        entry for entry in after["entries"] if entry["id"] == unreadable_id
    )
    assert after_unreadable == before_unreadable


def test_remove_deletes_only_library_copy_and_keeps_origin_and_manifest(tmp_path):
    source = create_pdf(tmp_path / "keep.pdf")
    home = tmp_path / "home"
    source_bytes = source.read_bytes()
    entry_id = import_entry(source, home)
    entry = read_index(home)["entries"][0]
    cache_path = manifest_file(home, entry["baseline_sha256"])

    result = invoke("remove", entry_id, home=home)

    assert result.returncode == 0
    assert source.read_bytes() == source_bytes
    assert not (home / "library" / "files" / entry_id).exists()
    assert read_index(home)["entries"] == []
    assert cache_path.exists()


def test_new_creates_valid_library_recipe_and_refuses_overwrite(tmp_path):
    source = create_pdf(tmp_path / "new.pdf", text="from library")
    home = tmp_path / "home"
    entry_id = import_entry(source, home)
    recipe = tmp_path / "recipe.interact"

    created = invoke("new", entry_id, recipe, home=home)

    assert created.returncode == 0
    generated = json.loads(recipe.read_text(encoding="utf-8"))
    assert [node["type"] for node in generated["nodes"]] == [
        "library_source",
        "extract_text",
        "viewer",
    ]
    assert generated["nodes"][0]["params"]["entry_id"] == entry_id
    assert generated["nodes"][0]["params"]["sha256"] == read_index(home)["entries"][0][
        "baseline_sha256"
    ]
    assert invoke("validate", recipe).returncode == 0

    run_result = invoke("run", recipe, home=home)
    assert run_result.returncode == 0
    assert run_result.stdout == b"from library\n"
    assert run_result.stderr == b""

    recipe.write_text("preserve existing file", encoding="utf-8")
    refused = invoke("new", entry_id, recipe, home=home)
    assert refused.returncode == 5
    assert recipe.read_text(encoding="utf-8") == "preserve existing file"


def test_library_source_detects_tampered_copy_and_missing_entry(tmp_path):
    source = create_pdf(tmp_path / "tamper.pdf")
    home = tmp_path / "home"
    entry_id = import_entry(source, home)
    entry = read_index(home)["entries"][0]
    recipe = tmp_path / "recipe.interact"
    make_library_recipe(recipe, entry_id, entry["baseline_sha256"])
    entry_copy(home, entry).write_bytes(b"tampered library copy")

    mismatch = invoke("run", recipe, home=home)
    assert mismatch.returncode == 3
    assert b"hash mismatch" in mismatch.stderr
    assert b"Traceback" not in mismatch.stderr

    missing = invoke("new", str(uuid.uuid4()), tmp_path / "missing.interact", home=home)
    assert missing.returncode == 3
    assert not (tmp_path / "missing.interact").exists()


def test_entry_ids_cannot_be_used_as_paths_outside_library(tmp_path):
    home = tmp_path / "home"
    source = create_pdf(tmp_path / "outside.pdf")
    entry_id = import_entry(source, home)
    outside = tmp_path / "sentinel.pdf"
    outside.write_bytes(b"do not use")
    recipe = make_library_recipe(
        tmp_path / "traversal.interact",
        "..\\..\\sentinel",
        "0" * 64,
    )

    result = invoke("run", recipe, home=home)
    create_result = invoke(
        "new",
        "..\\..\\sentinel",
        tmp_path / "outside.interact",
        home=home,
    )

    assert result.returncode == 3
    assert b"Traceback" not in result.stderr
    assert create_result.returncode == 3
    assert not (tmp_path / "outside.interact").exists()
    assert outside.read_bytes() == b"do not use"
    assert read_index(home)["entries"][0]["id"] == entry_id


def test_entry_directory_symlink_cannot_escape_library(tmp_path):
    source = create_pdf(tmp_path / "linked.pdf")
    home = tmp_path / "home"
    entry_id = import_entry(source, home)
    entry = read_index(home)["entries"][0]
    recipe = make_library_recipe(
        tmp_path / "linked.interact",
        entry_id,
        entry["baseline_sha256"],
    )
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / entry["filename"]).write_bytes(source.read_bytes())
    entry_directory = home / "library" / "files" / entry_id
    shutil.rmtree(entry_directory)
    try:
        entry_directory.symlink_to(outside, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"Directory symlinks are unavailable: {error}")

    result = invoke("run", recipe, home=home)

    assert result.returncode == 5
    assert b"Traceback" not in result.stderr
    assert (outside / entry["filename"]).read_bytes() == source.read_bytes()


def test_failed_non_pdf_import_leaves_no_entry_or_file(tmp_path):
    source = tmp_path / "not.pdf"
    source.write_bytes(b"not a PDF")
    home = tmp_path / "home"

    result = invoke("import", source, home=home)

    assert result.returncode == 3
    assert b"Traceback" not in result.stderr
    assert not (home / "library" / "index.json").exists()
    assert not list((home / "library" / "files").glob("**/*"))
    assert not list((home / "cache" / "manifests").glob("**/*"))
    assert source.read_bytes() == b"not a PDF"


def test_failed_index_write_leaves_previous_index_and_no_temp_file(
    tmp_path, monkeypatch
):
    home = library.resolve_home(tmp_path / "home")
    initial = {"index_version": 1, "entries": []}
    library._write_index(home, initial)
    index_path = home / "library" / "index.json"
    original = index_path.read_bytes()
    original_replace = os.replace

    def fail_index_replace(source, destination):
        if Path(destination) == index_path:
            raise OSError("simulated replace failure")
        original_replace(source, destination)

    monkeypatch.setattr(library.os, "replace", fail_index_replace)
    with pytest.raises(LibraryProblem, match="Cannot write library index"):
        library._write_index(
            home,
            {"index_version": 1, "entries": [{"id": "not committed"}]},
        )

    assert index_path.read_bytes() == original
    assert list(index_path.parent.glob("*.tmp")) == []


def test_failed_index_commit_rolls_back_new_entry_and_manifest(tmp_path, monkeypatch):
    source = create_pdf(tmp_path / "rollback.pdf")
    home = tmp_path / "home"

    def fail_index_write(*_args):
        raise LibraryProblem("simulated index write failure")

    monkeypatch.setattr(library, "_write_index", fail_index_write)
    with pytest.raises(LibraryProblem, match="simulated index write failure"):
        library.import_pdf(source, home)

    assert not (home / "library" / "index.json").exists()
    assert list((home / "library" / "files").glob("**/*")) == []
    assert list((home / "cache" / "manifests").glob("**/*")) == []
    assert source.exists()


@pytest.mark.parametrize(
    "command",
    ("import", "list", "info", "status", "remove", "new", "run"),
)
def test_corrupt_index_is_reported_and_never_overwritten(tmp_path, command):
    home = tmp_path / "home"
    index_path = home / "library" / "index.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(b"{broken index")
    before = index_path.read_bytes()
    identifier = str(uuid.uuid4())
    source = create_pdf(tmp_path / "source.pdf")
    recipe = tmp_path / "recipe.interact"
    make_library_recipe(recipe, identifier, "0" * 64)

    if command == "import":
        args = (command, source)
    elif command in {"info", "remove"}:
        args = (command, identifier)
    elif command == "new":
        args = (command, identifier, tmp_path / "new.interact")
    elif command == "run":
        args = (command, recipe)
    else:
        args = (command,)
    result = invoke(*args, home=home)

    assert result.returncode == 5
    assert b"corrupt" in result.stderr.lower()
    assert b"Traceback" not in result.stderr
    assert index_path.read_bytes() == before


def test_corrupt_index_with_unhashable_state_is_reported_without_traceback(tmp_path):
    home = tmp_path / "home"
    index_path = home / "library" / "index.json"
    index_path.parent.mkdir(parents=True)
    index_path.write_text(
        json.dumps(
            {
                "index_version": 1,
                "entries": [
                    {
                        "id": str(uuid.uuid4()),
                        "origin_path": str((tmp_path / "source.pdf").resolve()),
                        "baseline_sha256": "0" * 64,
                        "last_seen_origin_sha256": "0" * 64,
                        "pending_change_state": [],
                        "filename": "source.pdf",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = invoke("list", home=home)

    assert result.returncode == 5
    assert b"Traceback" not in result.stderr


def test_missing_home_environment_and_command_line_precedence(tmp_path):
    source = create_pdf(tmp_path / "home-test.pdf")
    env_home = tmp_path / "environment-home"
    cli_home = tmp_path / "command-home"
    environment = os.environ.copy()
    environment["INTERACT_HOME"] = str(env_home)

    from_environment = invoke("import", source, env=environment)
    assert from_environment.returncode == 0
    assert (env_home / "library" / "index.json").exists()

    from_cli = invoke(
        "import",
        source,
        home=cli_home,
        global_home=True,
        env=environment,
    )
    assert from_cli.returncode == 0
    assert (cli_home / "library" / "index.json").exists()
    assert len(read_index(cli_home)["entries"]) == 1
    assert len(read_index(env_home)["entries"]) == 1


def test_default_home_is_interact_under_home_directory(tmp_path):
    source = create_pdf(tmp_path / "default-home.pdf")
    environment = os.environ.copy()
    environment.pop("INTERACT_HOME", None)
    environment["USERPROFILE"] = str(tmp_path)
    environment["HOME"] = str(tmp_path)

    result = invoke("import", source, env=environment)

    assert result.returncode == 0
    assert (tmp_path / "Interact" / "library" / "index.json").exists()


def test_home_option_after_subcommand_wins_over_environment(tmp_path):
    source = create_pdf(tmp_path / "option-home.pdf")
    env_home = tmp_path / "env"
    explicit_home = tmp_path / "explicit"
    environment = os.environ.copy()
    environment["INTERACT_HOME"] = str(env_home)

    result = invoke("import", source, home=explicit_home, env=environment)

    assert result.returncode == 0
    assert (explicit_home / "library" / "index.json").exists()
    assert not (env_home / "library" / "index.json").exists()


def test_status_and_info_fail_on_library_home_problem(tmp_path):
    home_file = tmp_path / "not-a-directory"
    home_file.write_text("occupied", encoding="utf-8")

    for command in (("list",), ("status",)):
        result = invoke(*command, home=home_file)
        assert result.returncode == 5
        assert b"Traceback" not in result.stderr
