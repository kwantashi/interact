"""Asynchronous native Windows file dialogs with a portable fallback."""

from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes
from typing import Any, Sequence


class _OpenFilenameW(ctypes.Structure):
    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", wintypes.LPWSTR),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", wintypes.LPWSTR),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", wintypes.LPWSTR),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", wintypes.LPARAM),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


_OFN_OVERWRITEPROMPT = 0x00000002
_OFN_NOCHANGEDIR = 0x00000008
_OFN_FILEMUSTEXIST = 0x00001000
_OFN_EXPLORER = 0x00080000
_OPEN_FLAGS = _OFN_NOCHANGEDIR | _OFN_EXPLORER | _OFN_FILEMUSTEXIST
_SAVE_FLAGS = _OFN_NOCHANGEDIR | _OFN_EXPLORER | _OFN_OVERWRITEPROMPT
_FILE_BUFFER_SIZE = 32768


class _NativeDialog:
    def __init__(
        self,
        operation: str,
        title: str,
        filters: Sequence[str],
        default_path: str,
        owner: Any,
    ) -> None:
        self._operation = operation
        self._title = title
        self._filters = tuple(filters)
        self._default_path = default_path
        self._owner = owner
        self._done = threading.Event()
        self._result: Any = None
        self._error: Exception | None = None
        self._thread = threading.Thread(
            target=self._run,
            name="interact-file-dialog",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        initialized = False
        try:
            _initialize_com()
            initialized = True
            self._result = _show_native_dialog(
                self._operation,
                self._title,
                self._filters,
                self._default_path,
                self._owner,
            )
        except Exception as error:
            self._error = error
        finally:
            if initialized:
                try:
                    _uninitialize_com()
                except Exception as error:
                    if self._error is None:
                        self._error = error
            self._done.set()

    def ready(self) -> bool:
        return self._done.is_set()

    def result(self) -> Any:
        self._done.wait()
        if self._error is not None:
            raise self._error
        return self._result


def _is_windows() -> bool:
    return os.name == "nt"


def _get_active_window() -> Any:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_active_window = user32.GetActiveWindow
    get_active_window.argtypes = []
    get_active_window.restype = wintypes.HWND
    return get_active_window()


def _initialize_com() -> None:
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    co_initialize_ex = ole32.CoInitializeEx
    co_initialize_ex.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    co_initialize_ex.restype = ctypes.c_long
    result = co_initialize_ex(None, 0x2)
    if result < 0:
        raise OSError(result, "Could not initialize COM for the file dialog.")


def _uninitialize_com() -> None:
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    co_uninitialize = ole32.CoUninitialize
    co_uninitialize.argtypes = []
    co_uninitialize.restype = None
    co_uninitialize()


def _filter_string(filters: Sequence[str]) -> str:
    if not filters or len(filters) % 2:
        raise ValueError("File dialog filters must be description and pattern pairs.")
    return "\0".join(filters) + "\0\0"


def _show_native_dialog(
    operation: str,
    title: str,
    filters: Sequence[str],
    default_path: str,
    owner: Any,
) -> Any:
    comdlg32 = ctypes.WinDLL("comdlg32", use_last_error=True)
    function = (
        comdlg32.GetOpenFileNameW
        if operation == "open"
        else comdlg32.GetSaveFileNameW
    )
    function.argtypes = [ctypes.POINTER(_OpenFilenameW)]
    function.restype = wintypes.BOOL

    file_buffer = ctypes.create_unicode_buffer(_FILE_BUFFER_SIZE)
    if default_path:
        file_buffer.value = default_path
    filter_value = _filter_string(filters)
    flags = _OPEN_FLAGS if operation == "open" else _SAVE_FLAGS
    filename = _OpenFilenameW(
        lStructSize=ctypes.sizeof(_OpenFilenameW),
        hwndOwner=owner,
        lpstrFilter=filter_value,
        nFilterIndex=1,
        lpstrFile=ctypes.cast(file_buffer, wintypes.LPWSTR),
        nMaxFile=_FILE_BUFFER_SIZE,
        lpstrTitle=title,
        Flags=flags,
    )
    if function(ctypes.byref(filename)):
        path = file_buffer.value
        return [path] if operation == "open" else path

    comdlg32.CommDlgExtendedError.argtypes = []
    comdlg32.CommDlgExtendedError.restype = wintypes.DWORD
    error_code = comdlg32.CommDlgExtendedError()
    if error_code:
        raise OSError(error_code, f"Windows {operation} dialog failed.")
    return [] if operation == "open" else ""


def open_file(title: str, filters: Sequence[str]) -> Any:
    if not _is_windows():
        from imgui_bundle import portable_file_dialogs

        return portable_file_dialogs.open_file(title, filters=filters)
    owner = _get_active_window()
    return _NativeDialog("open", title, filters, "", owner)


def save_file(title: str, default_path: str, filters: Sequence[str]) -> Any:
    if not _is_windows():
        from imgui_bundle import portable_file_dialogs

        return portable_file_dialogs.save_file(title, default_path, filters)
    owner = _get_active_window()
    return _NativeDialog("save", title, filters, default_path, owner)
