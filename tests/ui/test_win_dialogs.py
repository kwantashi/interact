import ctypes
import threading

import pytest

from interact.ui import win_dialogs


@pytest.mark.parametrize(
    ("operation", "expected_result"),
    [
        ("open", ["C:\\docs\\paper.pdf"]),
        ("save", "C:\\docs\\recipe.interact"),
    ],
)
def test_native_dialog_runs_on_com_thread_with_gui_owner(
    monkeypatch, operation, expected_result
):
    gui_thread = threading.get_ident()
    owner_calls = []
    com_init_threads = []
    com_uninit_threads = []
    worker_calls = []
    started = threading.Event()
    finish = threading.Event()

    def get_owner():
        owner_calls.append(threading.get_ident())
        return 4321

    def show_dialog(kind, title, filters, default_path, owner):
        worker_calls.append(
            (threading.get_ident(), kind, title, tuple(filters), default_path, owner)
        )
        started.set()
        finish.wait(timeout=5)
        return expected_result

    monkeypatch.setattr(win_dialogs, "_is_windows", lambda: True)
    monkeypatch.setattr(win_dialogs, "_get_active_window", get_owner)
    monkeypatch.setattr(
        win_dialogs,
        "_initialize_com",
        lambda: com_init_threads.append(threading.get_ident()),
    )
    monkeypatch.setattr(
        win_dialogs,
        "_uninitialize_com",
        lambda: com_uninit_threads.append(threading.get_ident()),
    )
    monkeypatch.setattr(win_dialogs, "_show_native_dialog", show_dialog)

    try:
        if operation == "open":
            dialog = win_dialogs.open_file("Open recipe", ["Interact", "*.interact"])
            expected_args = ("open", "Open recipe", ("Interact", "*.interact"), "", 4321)
        else:
            dialog = win_dialogs.save_file(
                "Save recipe",
                "C:\\docs\\recipe.interact",
                ["Interact", "*.interact"],
            )
            expected_args = (
                "save",
                "Save recipe",
                ("Interact", "*.interact"),
                "C:\\docs\\recipe.interact",
                4321,
            )

        assert owner_calls == [gui_thread]
        assert started.wait(timeout=5)
        assert not dialog.ready()
        finish.set()

        assert dialog.result() == expected_result
        assert worker_calls[0][0] != gui_thread
        assert worker_calls[0][1:] == expected_args
        assert com_init_threads == [worker_calls[0][0]]
        assert com_uninit_threads == [worker_calls[0][0]]
    finally:
        finish.set()


def test_native_dialog_worker_error_is_raised_by_result(monkeypatch):
    monkeypatch.setattr(win_dialogs, "_is_windows", lambda: True)
    monkeypatch.setattr(win_dialogs, "_get_active_window", lambda: 4321)
    monkeypatch.setattr(win_dialogs, "_initialize_com", lambda: None)
    monkeypatch.setattr(win_dialogs, "_uninitialize_com", lambda: None)

    def fail_dialog(*_args):
        raise OSError("native dialog failed")

    monkeypatch.setattr(win_dialogs, "_show_native_dialog", fail_dialog)
    dialog = win_dialogs.open_file("Open", ["Files", "*.*"])

    with pytest.raises(OSError, match="native dialog failed"):
        dialog.result()
    assert dialog.ready()


@pytest.mark.parametrize(
    ("operation", "expected_flags", "expected_result"),
    [
        (
            "open",
            win_dialogs._OFN_NOCHANGEDIR
            | win_dialogs._OFN_EXPLORER
            | win_dialogs._OFN_FILEMUSTEXIST,
            ["C:\\selected\\source.pdf"],
        ),
        (
            "save",
            win_dialogs._OFN_NOCHANGEDIR
            | win_dialogs._OFN_EXPLORER
            | win_dialogs._OFN_OVERWRITEPROMPT,
            "C:\\selected\\recipe.interact",
        ),
    ],
)
def test_native_dialog_sets_windows_flags_filters_and_64_bit_signatures(
    monkeypatch, operation, expected_flags, expected_result
):
    captured = []
    selected_path = (
        "C:\\selected\\source.pdf"
        if operation == "open"
        else "C:\\selected\\recipe.interact"
    )

    class FakeFunction:
        argtypes = None
        restype = None

        def __init__(self, result):
            self.return_value = result

        def __call__(self, argument):
            filename = argument._obj
            captured.append(filename)
            address = ctypes.addressof(filename) + win_dialogs._OpenFilenameW.lpstrFile.offset
            buffer_pointer = ctypes.cast(
                address, ctypes.POINTER(ctypes.c_void_p)
            ).contents.value
            selected = ctypes.create_unicode_buffer(selected_path)
            ctypes.memmove(buffer_pointer, selected, ctypes.sizeof(selected))
            return self.return_value

    class FakeComdlg:
        GetOpenFileNameW = FakeFunction(True)
        GetSaveFileNameW = FakeFunction(True)
        CommDlgExtendedError = FakeFunction(0)

    fake_comdlg = FakeComdlg()
    monkeypatch.setattr(
        win_dialogs.ctypes,
        "WinDLL",
        lambda _name, **_kwargs: fake_comdlg,
    )

    result = win_dialogs._show_native_dialog(
        operation,
        "Choose file",
        ["PDF files", "*.pdf"],
        "",
        9876,
    )

    filename = captured[0]
    function = (
        fake_comdlg.GetOpenFileNameW
        if operation == "open"
        else fake_comdlg.GetSaveFileNameW
    )
    assert result == expected_result
    assert filename.hwndOwner == 9876
    assert filename.lpstrTitle == "Choose file"
    filter_address = (
        ctypes.addressof(filename) + win_dialogs._OpenFilenameW.lpstrFilter.offset
    )
    filter_pointer = ctypes.cast(
        filter_address, ctypes.POINTER(ctypes.c_void_p)
    ).contents.value
    assert ctypes.wstring_at(filter_pointer, len("PDF files\0*.pdf\0\0")) == (
        "PDF files\0*.pdf\0\0"
    )
    assert filename.Flags == expected_flags
    assert function.argtypes == [ctypes.POINTER(win_dialogs._OpenFilenameW)]
    assert function.restype is win_dialogs.wintypes.BOOL


@pytest.mark.parametrize(
    ("operation", "expected_result"),
    [("open", []), ("save", "")],
)
def test_native_dialog_cancel_returns_empty_result(monkeypatch, operation, expected_result):
    class FakeFunction:
        argtypes = None
        restype = None

        def __call__(self, *_args):
            return False

    class FakeComdlg:
        GetOpenFileNameW = FakeFunction()
        GetSaveFileNameW = FakeFunction()
        CommDlgExtendedError = FakeFunction()

    monkeypatch.setattr(
        win_dialogs.ctypes,
        "WinDLL",
        lambda _name, **_kwargs: FakeComdlg(),
    )

    assert (
        win_dialogs._show_native_dialog(
            operation, "Choose", ["Files", "*.*"], "", None
        )
        == expected_result
    )


@pytest.mark.parametrize("operation", ["open", "save"])
def test_portable_dialogs_remain_the_non_windows_fallback(monkeypatch, operation):
    from imgui_bundle import portable_file_dialogs

    calls = []
    monkeypatch.setattr(win_dialogs, "_is_windows", lambda: False)
    monkeypatch.setattr(
        portable_file_dialogs,
        "open_file",
        lambda *args, **kwargs: calls.append(("open", args, kwargs)) or "open-handle",
    )
    monkeypatch.setattr(
        portable_file_dialogs,
        "save_file",
        lambda *args, **kwargs: calls.append(("save", args, kwargs)) or "save-handle",
    )

    if operation == "open":
        result = win_dialogs.open_file("Open", ["Files", "*.txt"])
        assert result == "open-handle"
        assert calls == [("open", ("Open",), {"filters": ["Files", "*.txt"]})]
    else:
        result = win_dialogs.save_file("Save", "file.txt", ["Files", "*.txt"])
        assert result == "save-handle"
        assert calls == [("save", ("Save", "file.txt", ["Files", "*.txt"]), {})]
