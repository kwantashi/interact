from interact.ui import adapter, canvas


def test_document_preview_never_exposes_bytes():
    secret = b"private stand-in bytes"
    preview = canvas.preview_lines({"data": secret, "sha256": "abcdef1234567890", "path": "folder/report.pdf"})

    assert preview == ["Document: report.pdf", "SHA-256: abcdef123456", f"Size: {len(secret)} bytes"]
    assert all(secret.decode() not in line for line in preview)


def test_library_document_preview_uses_filename_and_metadata():
    preview = canvas.preview_lines({
        "data": b"library contents",
        "sha256": "1234567890abcdef",
        "entry_id": "book-7",
        "filename": "book.pdf",
    })

    assert preview == ["Document: book.pdf", "SHA-256: 1234567890ab", "Size: 16 bytes"]


def test_image_preview_lists_metadata_without_pixels():
    image = {
        "source_sha256": "aabbccddeeff0011",
        "page_number": 4,
        "index_on_page": 2,
        "pixel_size": {"width": 640, "height": 480},
    }

    assert canvas.preview_lines([image]) == ["Page 4, image 2: 640 x 480 px  SHA-256 aabbccddeeff"]


def test_viewer_preview_resolves_linked_upstream_output():
    graph = adapter.Graph.empty()
    source = graph.add_node("extract_text", (0.0, 0.0))
    viewer = graph.add_node("viewer", (1.0, 0.0))
    graph.connect(source.outputs[0], viewer.inputs[0])
    state = canvas.CanvasState(graph=graph)
    state.node_outputs = {source.file_id: {"text": "stand-in text"}, viewer.file_id: {}}

    assert canvas.preview_for_node(state, viewer) == "stand-in text"


def test_node_body_preview_is_short():
    assert canvas.node_preview_snippet("x" * 180) == "x" * 97 + "..."


def test_text_preview_shows_nonempty_lines_with_existing_clipping():
    value = "first\n\n  \nsecond line\nthird"

    assert canvas.preview_lines(value) == ["first", "second line", "third"]
    assert canvas.bounded_preview_lines(value, max_lines=2, max_chars=8) == ["first", "secon..."]


def test_text_preview_only_reads_the_first_2000_characters():
    assert canvas.preview_lines("\n" * 2000 + "outside the preview limit") == []


def test_side_panel_preview_is_bounded_by_lines_and_characters():
    value = ["a" * 100, "b" * 100, "c" * 100, "d" * 100, "e" * 100, "f" * 100]

    lines = canvas.bounded_preview_lines(value, max_lines=3, max_chars=10)

    assert lines == ["aaaaaaa...", "bbbbbbb...", "ccccccc..."]


def test_add_menu_search_is_grouped():
    assert canvas.matching_add_nodes("pdf") == {"Sources": ["pdf_source"]}
    assert canvas.matching_add_nodes("gallery") == {"Outputs": ["gallery"]}
    assert canvas.matching_add_nodes("extract") == {"Activities": ["extract_text", "extract_images"]}


def test_open_add_menu_defers_mouse_position_to_gui_frame(monkeypatch):
    state = canvas.CanvasState()

    state.open_add_menu()

    assert state.add_menu_open
    assert state.add_menu_position.x == 0.0
    assert state.add_menu_position.y == 0.0


def test_frame_sets_add_menu_mouse_position():
    state = canvas.CanvasState()
    state.open_add_menu()
    state.add_menu_position = canvas.ImVec2(120.0, 90.0)

    assert state.add_menu_open
    assert state.add_menu_position.x == 120.0
    assert state.add_menu_position.y == 90.0


def test_node_body_has_no_output_before_run():
    graph = adapter.Graph.empty()
    node = graph.add_node("extract_text", (0.0, 0.0))
    state = canvas.CanvasState(graph=graph)

    assert canvas.preview_for_node(state, node) is None
