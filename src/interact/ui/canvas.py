"""ImGui node-editor rendering and interaction routing."""

from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from imgui_bundle import hello_imgui, imgui, imgui_node_editor as ed, ImVec2, ImVec4  # type: ignore[import-not-found]

from interact.ui import adapter, theme

ADD_MENU_GROUPS = {
    "Sources": {"pdf_source", "library_source"},
    "Activities": {"extract_text", "extract_images", "pick", "group", "merge"},
    "Outputs": {"viewer", "gallery"},
}

ADD_MENU_GROUPS = {
    "Sources": {"pdf_source", "library_source"},
    "Activities": {"extract_text", "extract_images", "pick", "group", "merge"},
    "Outputs": {"viewer", "gallery"},
}

DISPLAY_TITLES = {
    "pdf_source": "PDF Source",
    "library_source": "Library Source",
    "extract_text": "Extract Text",
    "extract_images": "Extract Images",
    "viewer": "Viewer",
    "gallery": "Gallery",
    "pick": "Pick",
    "group": "Group",
    "merge": "Merge",
}

ImageReferenceKey = tuple[str, int, int]


@dataclass
class CanvasState:
    graph: adapter.Graph = field(default_factory=adapter.initial_graph)
    editor: Any = None
    placed_nodes: set[int] = field(default_factory=set)
    add_position: ImVec2 = field(default_factory=ImVec2)
    add_menu_open: bool = False
    add_menu_position: ImVec2 = field(default_factory=ImVec2)
    add_menu_search: str = ""
    context_menu_node_id: int | None = None
    pending_error: str = ""
    fit_on_frame: int = 2
    frame: int = 0
    canvas_size: tuple[float, float] = (0.0, 0.0)
    submitted_node_ids: tuple[int, ...] = ()
    submitted_link_ids: tuple[int, ...] = ()
    status_visible: bool = False
    node_states: dict[str, str] = field(default_factory=dict)
    node_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    node_errors: dict[str, dict[str, str]] = field(default_factory=dict)
    thumbnail_pngs: dict[ImageReferenceKey, bytes] = field(default_factory=dict)
    stale_node_ids: set[str] = field(default_factory=set)
    collapsed_node_ids: set[str] = field(default_factory=set)
    on_semantic_change: Callable[[set[str], set[str], adapter.Graph], None] | None = None
    on_position_change: Callable[[adapter.Graph], None] | None = None
    on_run_to_node: Callable[[int], None] | None = None
    position_before_snapshot: adapter.Graph | None = None
    locked_node_ids: set[str] = field(default_factory=set)
    job_active: bool = False

    def semantic_change(
        self,
        affected_node_ids: set[str],
        removed_node_ids: set[str] | None = None,
        before: adapter.Graph | None = None,
    ) -> None:
        if self.on_semantic_change is not None:
            self.on_semantic_change(affected_node_ids, removed_node_ids or set(), before or copy.deepcopy(self.graph))

    def set_all_previews_collapsed(self, collapsed: bool) -> None:
        if collapsed:
            self.collapsed_node_ids = {
                node.file_id for node in self.graph.nodes if preview_for_node(self, node) is not None
            }
        else:
            self.collapsed_node_ids.clear()

    def toggle_preview(self, node_id: str) -> None:
        if node_id in self.collapsed_node_ids:
            self.collapsed_node_ids.remove(node_id)
        else:
            self.collapsed_node_ids.add(node_id)

    def open_add_menu(self) -> None:
        self.add_menu_open = True
        self.add_menu_search = ""

    def create_editor(self) -> None:
        config = ed.Config()
        config.settings_file = None
        config.force_window_content_width_to_node_width = True
        config.node_min_content_width = 0.0
        config.enable_smooth_zoom = True
        self.editor = ed.create_editor(config)


def matching_add_nodes(search: str) -> dict[str, list[str]]:
    query = search.lower()
    matches: dict[str, list[str]] = {}
    for group_name, type_names in ADD_MENU_GROUPS.items():
        group_matches = [
            name
            for name in adapter.NODE_TYPES
            if name in type_names
            and (not query or query in name.lower() or query in adapter.NODE_DISPLAY_NAMES[name].lower())
        ]
        if group_matches:
            matches[group_name] = group_matches
    return matches


def matching_add_nodes(search: str) -> dict[str, list[str]]:
    query = search.lower()
    matches: dict[str, list[str]] = {}
    for group_name, type_names in ADD_MENU_GROUPS.items():
        group_matches = [
            name
            for name in adapter.NODE_TYPES
            if name in type_names
            and (not query or query in name.lower() or query in adapter.NODE_DISPLAY_NAMES[name].lower())
        ]
        if group_matches:
            matches[group_name] = group_matches
    return matches


def _draw_socket(
    port: adapter.Port,
    linked: bool,
    output: bool,
    row_y: float,
    node_left: float,
    node_right: float,
) -> None:
    color = theme.TYPE_COLORS[port.data_type]
    ed.begin_pin(ed.PinId(port.id), ed.PinKind.input if port.direction == "input" else ed.PinKind.output)
    ed.pin_pivot_alignment(ImVec2(1.0 if output else 0.0, 0.5))
    ed.pin_pivot_size(ImVec2(0.0, 0.0))
    radius = theme.SIZES["socket_radius"]
    diameter = radius * 2.0
    cursor = ImVec2(node_right - diameter if output else node_left, row_y)
    imgui.set_cursor_screen_pos(cursor)
    imgui.dummy(ImVec2(diameter, diameter))
    center = cursor + ImVec2(diameter if output else 0.0, radius)
    draw = imgui.get_window_draw_list()
    color_u32 = imgui.get_color_u32(color)
    draw.add_circle_filled(center, radius * (0.72 if linked else 0.52), color_u32)
    draw.add_circle(center, radius, color_u32, thickness=1.8)
    ed.end_pin()
    imgui.set_item_tooltip(f"{port.name}: {port.data_type}")


def _draw_header(state: CanvasState, node: adapter.Node, top_left: ImVec2, width: float, height: float) -> None:
    spec = node.spec
    bottom_right = top_left + ImVec2(width, height)
    draw = imgui.get_window_draw_list()
    header_color = imgui.get_color_u32(theme.CATEGORY_COLORS[spec.category])
    rounding = theme.SIZES["node_rounding"]
    draw.add_rect_filled(top_left, bottom_right, header_color, rounding)
    draw.add_rect_filled(top_left + ImVec2(0.0, rounding), bottom_right, header_color)
    draw.add_text(
        top_left + ImVec2(13.0, 8.0),
        imgui.get_color_u32(theme.COLORS["text"]),
        node.name or DISPLAY_TITLES[node.type_name],
    )
    node_status = state.node_states.get(node.file_id)
    status = (
        "skipped"
        if node_status == "skipped"
        else "stale"
        if node.file_id in state.stale_node_ids
        else node_status
    )
    if status:
        status_width = imgui.calc_text_size(status).x
        badge_min = top_left + ImVec2(width - status_width - 20.0, 5.0)
        badge_max = top_left + ImVec2(width - 6.0, height - 5.0)
        draw.add_rect_filled(badge_min, badge_max, imgui.get_color_u32(ImVec4(0.055, 0.06, 0.065, 0.96)), 5.0)
        draw.add_text(
            top_left + ImVec2(width - status_width - 13.0, 8.0),
            imgui.get_color_u32(ImVec4(1.0, 1.0, 1.0, 1.0)),
            status,
        )
    imgui.dummy(ImVec2(theme.SIZES["node_width"], theme.SIZES["header_height"]))


def _draw_port_row(
    state: CanvasState,
    port: adapter.Port,
    output: bool,
    row_y: float,
    node_left: float,
    node_right: float,
) -> None:
    diameter = theme.SIZES["socket_radius"] * 2.0
    edge_gap = 8.0
    text_width = imgui.calc_text_size(port.name).x
    text_x = node_right - diameter - edge_gap - text_width if output else node_left + diameter + edge_gap
    text_y = row_y + (diameter - imgui.get_font_size()) * 0.5
    imgui.get_window_draw_list().add_text(
        ImVec2(text_x, text_y), imgui.get_color_u32(theme.COLORS["text"]), port.name
    )
    linked = any(
        (link.output_port_id if output else link.input_port_id) == port.id
        for link in state.graph.links
    )
    _draw_socket(port, linked, output, row_y, node_left, node_right)


def preview_lines(value: Any) -> list[str]:
    """Format engine output for display without exposing document bytes."""
    if isinstance(value, dict) and value.get("kind") == "image_group":
        return ["Image group"] + _image_lines(value.get("images", []))
    if isinstance(value, dict) and isinstance(value.get("data"), bytes):
        filename = value.get("filename") or Path(str(value.get("path", ""))).name or "Document"
        digest = str(value.get("sha256", ""))
        size = len(value["data"])
        return [f"Document: {filename}", f"SHA-256: {digest[:12]}", f"Size: {size} bytes"]
    if isinstance(value, list):
        return _image_lines(value)
    if isinstance(value, str):
        return [line for line in value[:2000].splitlines() if line.strip()]
    return [str(value)]


def node_preview_snippet(value: Any, max_chars: int = 100) -> str:
    lines = preview_lines(value)[:3]
    clipped = [line if len(line) <= max_chars else line[: max_chars - 3] + "..." for line in lines]
    return "\n".join(clipped)


def bounded_preview_lines(value: Any, max_lines: int = 5, max_chars: int = 72) -> list[str]:
    lines = preview_lines(value)[:max_lines]
    return [line if len(line) <= max_chars else line[: max_chars - 3] + "..." for line in lines]


def _image_lines(images: list[Any]) -> list[str]:
    lines = []
    for image in images:
        if not isinstance(image, dict):
            lines.append(str(image))
            continue
        size = image.get("pixel_size", {})
        lines.append(
            f"Page {image.get('page_number', '?')}, image {image.get('index_on_page', '?')}: "
            f"{size.get('width', '?')} x {size.get('height', '?')} px  "
            f"SHA-256 {str(image.get('source_sha256', ''))[:12]}"
        )
    return lines


def image_collection_items(value: Any) -> tuple[list[Any], bool] | None:
    if isinstance(value, list):
        return value, False
    if isinstance(value, dict) and value.get("kind") == "image_group":
        images = value.get("images")
        return (images if isinstance(images, list) else []), True
    return None


def image_reference_key(value: Any) -> ImageReferenceKey | None:
    if not isinstance(value, dict):
        return None
    source_sha256 = value.get("source_sha256")
    page_number = value.get("page_number")
    index_on_page = value.get("index_on_page")
    if (
        not isinstance(source_sha256, str)
        or not source_sha256
        or type(page_number) is not int
        or page_number < 1
        or type(index_on_page) is not int
        or index_on_page < 1
    ):
        return None
    return source_sha256, page_number, index_on_page


def draw_image_collection(
    value: Any,
    thumbnail_pngs: dict[ImageReferenceKey, bytes],
    max_images: int,
    color: ImVec4 | None = None,
) -> bool:
    collection = image_collection_items(value)
    if collection is None:
        return False
    images, is_group = collection
    if is_group:
        imgui.text("Image group")

    visible_images = images[:max_images]
    available_width = max(1.0, imgui.get_content_region_avail().x)
    max_cell_size = 96.0
    columns = max(1, int(available_width // max_cell_size))
    cell_width = available_width / columns
    for index, image in enumerate(visible_images):
        if index % columns:
            imgui.same_line()
        imgui.begin_group()
        screen_x = imgui.get_cursor_screen_pos().x
        imgui.push_text_wrap_pos(screen_x + cell_width)
        key = image_reference_key(image)
        png_bytes = thumbnail_pngs.get(key) if key is not None else None
        if png_bytes is None:
            line = _image_lines([image])[0]
            if color is None:
                imgui.text_wrapped(line)
            else:
                imgui.text_colored(color, line)
        else:
            cache_key = hashlib.sha256(png_bytes).hexdigest()
            rendered = hello_imgui.image_and_size_from_encoded_data(
                png_bytes,
                cache_key,
            )
            image_width = rendered.size.x
            image_height = rendered.size.y
            if image_width > 0.0 and image_height > 0.0:
                scale = min(1.0, cell_width / image_width, max_cell_size / image_height)
                imgui.image(
                    imgui.ImTextureRef(rendered.texture_id),
                    ImVec2(image_width * scale, image_height * scale),
                )
            else:
                line = _image_lines([image])[0]
                if color is None:
                    imgui.text_wrapped(line)
                else:
                    imgui.text_colored(color, line)
        imgui.pop_text_wrap_pos()
        imgui.end_group()

    if len(images) > max_images:
        imgui.text(f"+{len(images) - max_images} more")
    return True


def preview_for_node(state: CanvasState, node: adapter.Node) -> Any:
    outputs = state.node_outputs.get(node.file_id)
    if outputs:
        return next(iter(outputs.values()))
    if node.type_name in {"viewer", "gallery"} and node.inputs:
        input_port = node.inputs[0]
        link = next((link for link in state.graph.links if link.input_port_id == input_port.id), None)
        if link is not None:
            source = state.graph.find_port(link.output_port_id)
            source_node = state.graph.find_node(source.node_id) if source is not None else None
            source_outputs = state.node_outputs.get(source_node.file_id, {}) if source_node else {}
            return source_outputs.get(source.name) if source is not None else None
    return None


def _draw_node(state: CanvasState, node: adapter.Node) -> None:
    node_id = ed.NodeId(node.id)
    if node.id not in state.placed_nodes:
        ed.set_node_position(node_id, ImVec2(*node.position))
        state.placed_nodes.add(node.id)

    ed.begin_node(node_id)
    imgui.push_id(node.id)
    layout_left = imgui.get_cursor_screen_pos().x
    node_position = ed.get_node_position(node_id)
    node_size = ed.get_node_size(node_id)
    node_top_left = imgui.get_cursor_screen_pos()
    node_left = node_top_left.x
    node_width = node_size.x if node_size.x > 0.0 else theme.SIZES["node_width"] + 8.0
    node_right = node_left + node_width
    _draw_header(state, node, node_top_left, node_width, theme.SIZES["header_height"])

    row_height = theme.SIZES["socket_radius"] * 2.0 + 12.0
    if node.outputs:
        row_y = imgui.get_cursor_screen_pos().y
        _draw_port_row(state, node.outputs[0], True, row_y, node_left, node_right)
        imgui.set_cursor_screen_pos(ImVec2(layout_left, row_y))
        imgui.dummy(ImVec2(theme.SIZES["node_width"], row_height))
    if node.inputs:
        row_y = imgui.get_cursor_screen_pos().y
        _draw_port_row(state, node.inputs[0], False, row_y, node_left, node_right)
        imgui.set_cursor_screen_pos(ImVec2(layout_left, row_y))
        imgui.dummy(ImVec2(theme.SIZES["node_width"], row_height))

    value = preview_for_node(state, node)
    if value is not None:
        imgui.dummy(ImVec2(1.0, 8.0))
        imgui.separator()
        imgui.text("Preview")
        imgui.same_line()
        imgui.push_id(f"collapse-{node.file_id}")
        if imgui.small_button("Expand" if node.file_id in state.collapsed_node_ids else "Collapse"):
            state.toggle_preview(node.file_id)
        imgui.pop_id()
    if value is not None and node.file_id not in state.collapsed_node_ids:
        preview_pos = imgui.get_cursor_screen_pos()
        imgui.set_cursor_screen_pos(ImVec2(preview_pos.x + theme.SIZES["content_padding"], preview_pos.y))
        if not draw_image_collection(
            value,
            state.thumbnail_pngs,
            12,
            theme.COLORS["muted"],
        ):
            imgui.push_text_wrap_pos(node_right - theme.SIZES["content_padding"])
            imgui.text_colored(theme.COLORS["muted"], "\n".join(bounded_preview_lines(value, 3, 48)))
            imgui.pop_text_wrap_pos()
    node_error = state.node_errors.get(node.file_id)
    if node_error:
        imgui.text_colored(theme.COLORS["warning"], node_error["kind"])
        imgui.text_wrapped(node_error["message"])
    imgui.dummy(ImVec2(theme.SIZES["node_width"] - 16.0, 1.0))
    imgui.pop_id()
    ed.end_node()
    node_draw_list = ed.get_node_background_draw_list(node_id)
    if node_size.x > 0.0 and node_size.y > 0.0:
        node_draw_list.add_rect_filled(
            node_position,
            node_position + node_size,
            imgui.get_color_u32(theme.COLORS["node"]),
            theme.SIZES["node_rounding"],
        )


def _draw_links(graph: adapter.Graph) -> None:
    for link in graph.links:
        output = ed.PinId(link.output_port_id)
        input_port = ed.PinId(link.input_port_id)
        source = graph.find_port(link.output_port_id)
        color = theme.TYPE_COLORS[source.data_type] if source is not None else theme.COLORS["link"]
        ed.link(ed.LinkId(link.id), output, input_port, color, theme.SIZES["link_thickness"])


def _handle_new_links(state: CanvasState, before: adapter.Graph) -> None:
    if not ed.begin_create(theme.COLORS["accent"], theme.SIZES["link_thickness"]):
        return
    start_id, end_id = ed.PinId(), ed.PinId()
    if ed.query_new_link(start_id, end_id):
        start = state.graph.find_port(start_id.id()) if start_id else None
        end = state.graph.find_port(end_id.id()) if end_id else None
        if start is not None and end is not None:
            output, input_port = (start, end) if start.direction == "output" else (end, start)
            target_node = state.graph.find_node(input_port.node_id)
            error = (
                "Locked while running"
                if target_node is not None and target_node.file_id in state.locked_node_ids
                else state.graph.connection_error(output, input_port)
            )
            if error:
                state.pending_error = error
                ed.reject_new_item(theme.COLORS["warning"], 2.0)
                imgui.set_tooltip(error)
            else:
                imgui.set_tooltip("Release to connect")
                if ed.accept_new_item():
                    state.graph.connect(output, input_port)
                    target_node = state.graph.find_node(input_port.node_id)
                    if target_node is not None:
                        state.semantic_change({target_node.file_id}, before=before)
                    state.pending_error = ""
    ed.end_create()


def _node_deletion_locked(state: CanvasState, node: adapter.Node | None) -> bool:
    if node is None:
        return False
    if node.file_id in state.locked_node_ids:
        return True
    output_ids = {port.id for port in node.outputs}
    for link in state.graph.links:
        if link.output_port_id not in output_ids:
            continue
        input_port = state.graph.find_port(link.input_port_id)
        target_node = (
            state.graph.find_node(input_port.node_id)
            if input_port is not None
            else None
        )
        if target_node is not None and target_node.file_id in state.locked_node_ids:
            return True
    return False


def _handle_deletions(state: CanvasState, before: adapter.Graph) -> None:
    if not ed.begin_delete():
        return
    link_id = ed.LinkId()
    while ed.query_deleted_link(link_id):
        link = next(
            (item for item in state.graph.links if item.id == link_id.id()),
            None,
        )
        input_port = (
            state.graph.find_port(link.input_port_id) if link is not None else None
        )
        target_node = (
            state.graph.find_node(input_port.node_id)
            if input_port is not None
            else None
        )
        if target_node is not None and target_node.file_id in state.locked_node_ids:
            ed.reject_deleted_item()
        elif ed.accept_deleted_item():
            state.graph.remove_link(link_id.id())
            if target_node is not None:
                state.semantic_change({target_node.file_id}, before=before)

    node_id = ed.NodeId()
    while ed.query_deleted_node(node_id):
        node = state.graph.find_node(node_id.id())
        if _node_deletion_locked(state, node):
            ed.reject_deleted_item()
        elif ed.accept_deleted_item():
            removed = {node.file_id} if node is not None else set()
            affected = set()
            if node is not None:
                output_ids = {port.id for port in node.outputs}
                for link in state.graph.links:
                    if link.output_port_id in output_ids:
                        input_port = state.graph.find_port(link.input_port_id)
                        target = state.graph.find_node(input_port.node_id) if input_port is not None else None
                        if target is not None:
                            affected.add(target.file_id)
            state.graph.remove_node(node_id.id())
            if node is not None:
                state.semantic_change(affected, removed, before)
    ed.end_delete()


def _handle_context_menu(state: CanvasState, before: adapter.Graph) -> None:
    if state.add_menu_open:
        state.add_position = ed.screen_to_canvas(state.add_menu_position)
        imgui.set_next_window_pos(state.add_menu_position)
        imgui.open_popup("Add node")
        state.add_menu_open = False
    if ed.show_background_context_menu():
        state.add_position = ed.get_mouse_pos_on_canvas()
        state.add_menu_search = ""
        imgui.open_popup("Add node")
    if imgui.begin_popup("Add node"):
        changed, state.add_menu_search = imgui.input_text("##Add search", state.add_menu_search)
        for group_name, matches in matching_add_nodes(state.add_menu_search).items():
            imgui.separator_text(group_name)
            for name in matches:
                if imgui.menu_item_simple(adapter.NODE_DISPLAY_NAMES[name]):
                    state.graph.add_node(name, (state.add_position.x, state.add_position.y))
                    state.semantic_change(set(), before=before)
                    imgui.close_current_popup()
        imgui.end_popup()

    node_id = ed.NodeId()
    if ed.show_node_context_menu(node_id):
        candidate_id = node_id.id()
        state.context_menu_node_id = (
            candidate_id if state.graph.find_node(candidate_id) is not None else None
        )
        imgui.open_popup("Node actions")
    if imgui.begin_popup("Node actions"):
        context_node_id = state.context_menu_node_id
        context_node = (
            state.graph.find_node(context_node_id)
            if context_node_id is not None
            else None
        )
        imgui.begin_disabled(state.job_active)
        run_to_here = imgui.menu_item_simple("Run to here")
        imgui.end_disabled()
        if (
            run_to_here
            and not state.job_active
            and context_node is not None
            and state.on_run_to_node is not None
        ):
            state.on_run_to_node(context_node.id)
        deletion_locked = _node_deletion_locked(state, context_node)
        imgui.begin_disabled(deletion_locked)
        delete_node = imgui.menu_item_simple("Delete node")
        imgui.end_disabled()
        if delete_node and not deletion_locked and context_node is not None:
            ed.delete_node(ed.NodeId(context_node.id))
        imgui.end_popup()
    else:
        state.context_menu_node_id = None


def draw_canvas(state: CanvasState, size: ImVec2) -> None:
    graph_before = copy.deepcopy(state.graph)
    position_changed = False
    previous_editor = ed.get_current_editor()
    ed.set_current_editor(state.editor)
    ed.begin("##interact-node-canvas", size)
    screen_size = ed.get_screen_size()
    state.canvas_size = (screen_size.x, screen_size.y)
    for node in state.graph.nodes:
        _draw_node(state, node)
        position = ed.get_node_position(ed.NodeId(node.id))
        if position.x < 1e30 and position.y < 1e30:
            if node.position != (position.x, position.y):
                position_changed = True
                if state.position_before_snapshot is None:
                    state.position_before_snapshot = graph_before
            node.position = (position.x, position.y)
    state.submitted_node_ids = tuple(node.id for node in state.graph.nodes)
    _draw_links(state.graph)
    state.submitted_link_ids = tuple(link.id for link in state.graph.links)
    _handle_new_links(state, graph_before)
    _handle_deletions(state, graph_before)
    _handle_context_menu(state, graph_before)
    ed.end()

    if (
        state.position_before_snapshot is not None
        and not position_changed
        and not imgui.is_mouse_down(0)
    ):
        if state.on_position_change is not None:
            state.on_position_change(state.position_before_snapshot)
        state.position_before_snapshot = None

    if state.frame == state.fit_on_frame and state.graph.nodes:
        ed.navigate_to_content(0.0)
        if ed.get_current_zoom() < 1.0:
            ed.set_zoom(1.0)
    state.frame += 1
    if previous_editor is not None:
        ed.set_current_editor(previous_editor)
