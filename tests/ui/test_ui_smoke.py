from __future__ import annotations

from pathlib import Path

from imgui_bundle import imgui_node_editor as ed  # type: ignore[import-not-found]
from imgui_bundle.immapp import testing

from interact.ui import app, canvas


def test_initial_graph_is_submitted_in_real_frames(tmp_path: Path) -> None:
    state = app.AppState()
    frame_count = 0
    callback_errors: list[BaseException] = []
    screenshot = tmp_path / "interact-u1-smoke.png"

    def gui() -> None:
        nonlocal frame_count
        try:
            app.draw_app(state)
        except BaseException as error:
            callback_errors.append(error)
            raise
        frame_count += 1

    def verify_frame(ctx: object) -> None:
        testing.capture(ctx, str(screenshot))  # type: ignore[arg-type]

    try:
        testing.run(
            gui_function=gui,
            test_function=verify_frame,
            window_title="Interact U1 smoke test",
            window_size=(1360, 860),
            run_speed=testing.TestRunSpeed.normal,
        )
    finally:
        if state.canvas.editor is not None:
            ed.destroy_editor(state.canvas.editor)

    assert not callback_errors
    assert frame_count >= 3
    assert state.canvas.canvas_size[0] > 0 and state.canvas.canvas_size[1] > 0
    assert len(state.canvas.submitted_node_ids) == 0
    assert len(state.canvas.submitted_link_ids) == 0
    assert state.canvas.status_visible
    assert screenshot.is_file()