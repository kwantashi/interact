from imgui_bundle import imgui

from interact.ui.theme import apply_imgui_style


def test_popups_use_opaque_background():
    context = imgui.create_context()
    try:
        apply_imgui_style()
        style = imgui.get_style()
        assert style.color_(imgui.Col_.popup_bg).w == 1.0
        assert style.popup_rounding >= 0.0
    finally:
        imgui.destroy_context(context)
