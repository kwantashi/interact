"""Single source for UI colors and dimensions."""

from imgui_bundle import imgui, imgui_node_editor as ed, ImVec4  # type: ignore[import-not-found]


COLORS = {
    "app_bg": ImVec4(0.105, 0.112, 0.118, 1.0),
    "toolbar": ImVec4(0.145, 0.153, 0.16, 1.0),
    "canvas": ImVec4(0.105, 0.112, 0.118, 1.0),
    "grid": ImVec4(0.205, 0.215, 0.222, 1.0),
    "node": ImVec4(0.18, 0.19, 0.198, 1.0),
    "node_border": ImVec4(0.29, 0.30, 0.31, 1.0),
    "text": ImVec4(0.89, 0.90, 0.89, 1.0),
    "muted": ImVec4(0.59, 0.62, 0.63, 1.0),
    "accent": ImVec4(0.94, 0.48, 0.23, 1.0),
    "link": ImVec4(0.78, 0.82, 0.80, 1.0),
    "success": ImVec4(0.42, 0.74, 0.56, 1.0),
    "warning": ImVec4(0.95, 0.43, 0.32, 1.0),
}

CATEGORY_COLORS = {
    "Source": ImVec4(0.30, 0.59, 0.76, 1.0),
    "Extract": ImVec4(0.76, 0.52, 0.27, 1.0),
    "Inspect": ImVec4(0.35, 0.67, 0.57, 1.0),
    "Organize": ImVec4(0.67, 0.48, 0.69, 1.0),
    "Combine": ImVec4(0.78, 0.40, 0.34, 1.0),
}

TYPE_COLORS = {
    "Document": ImVec4(0.38, 0.68, 0.83, 1.0),
    "Text": ImVec4(0.86, 0.75, 0.40, 1.0),
    "Image (list)": ImVec4(0.45, 0.77, 0.59, 1.0),
}

SIZES = {
    "toolbar_height": 46.0,
    "status_height": 28.0,
    "node_width": 252.0,
    "header_height": 36.0,
    "socket_radius": 6.0,
    "link_thickness": 3.0,
    "node_rounding": 8.0,
    "node_border": 1.2,
    "grid_size": 24.0,
    "content_padding": 14.0,
}


def apply_node_editor_style() -> None:
    style = ed.get_style()
    style.grid_size = imgui.ImVec2(SIZES["grid_size"], SIZES["grid_size"])
    style.node_padding = ImVec4(0.0, 0.0, 0.0, 0.0)
    style.node_rounding = SIZES["node_rounding"]
    style.node_border_width = SIZES["node_border"]
    style.pin_radius = SIZES["socket_radius"]
    style.link_strength = 120.0
    style.angled_links = False
    style.set_color_(ed.StyleColor.bg, COLORS["canvas"])
    style.set_color_(ed.StyleColor.grid, COLORS["grid"])
    node_color = COLORS["node"]
    style.set_color_(ed.StyleColor.node_bg, ImVec4(node_color.x, node_color.y, node_color.z, 1.0))
    style.set_color_(ed.StyleColor.node_border, COLORS["node_border"])
    style.set_color_(ed.StyleColor.hov_node_border, COLORS["accent"])
    style.set_color_(ed.StyleColor.sel_node_border, COLORS["accent"])


def apply_imgui_style() -> None:
    style = imgui.get_style()
    style.window_rounding = 0.0
    style.frame_rounding = 4.0
    style.window_padding = imgui.ImVec2(0.0, 0.0)
    style.item_spacing = imgui.ImVec2(8.0, 7.0)
    style.set_color_(imgui.Col_.window_bg, COLORS["app_bg"])
    style.set_color_(imgui.Col_.text, COLORS["text"])
    style.set_color_(imgui.Col_.button, COLORS["toolbar"])
    style.set_color_(imgui.Col_.button_hovered, ImVec4(0.25, 0.27, 0.28, 1.0))
    style.set_color_(imgui.Col_.button_active, COLORS["accent"])
    style.set_color_(imgui.Col_.popup_bg, ImVec4(0.145, 0.153, 0.16, 1.0))
    style.set_color_(imgui.Col_.window_bg, COLORS["app_bg"])
    style.popup_rounding = 6.0
