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


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", wintypes.DWORD),
        ("data2", wintypes.WORD),
        ("data3", wintypes.WORD),
        ("data4", ctypes.c_ubyte * 8),
    ]


_OFN_OVERWRITEPROMPT = 0x00000002
_OFN_NOCHANGEDIR = 0x00000008
_OFN_FILEMUSTEXIST = 0x00001000
_OFN_EXPLORER = 0x00080000
_OPEN_FLAGS = _OFN_NOCHANGEDIR | _OFN_EXPLORER | _OFN_FILEMUSTEXIST
_SAVE_FLAGS = _OFN_NOCHANGEDIR | _OFN_EXPLORER | _OFN_OVERWRITEPROMPT
_FILE_BUFFER_SIZE = 32768
_FOS_PICKFOLDERS = 0x00000020
_FOS_FORCEFILESYSTEM = 0x00000040
_FOS_PATHMUSTEXIST = 0x00000800
_SIGDN_FILESYSPATH = 0x80058000


def _guid(value: str) -> _Guid:
    parts = value.strip("{}").split("-")
    return _Guid(
        int(parts[0], 16),
        int(parts[1], 16),
        int(parts[2], 16),
        (ctypes.c_ubyte * 8).from_buffer_copy(bytes.fromhex("".join(parts[3:]))),
    )


def _com_method(
    interface: Any,
    index: int,
    result_type: Any,
    argument_types: Sequence[Any],
) -> Any:
    vtable = ctypes.cast(
        interface,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
    ).contents
    function = ctypes.WINFUNCTYPE(
        result_type,
        ctypes.c_void_p,
        *argument_types,
    )(vtable[index])
    return function


def _check_hresult(result: int, message: str) -> None:
    if result < 0:
        raise OSError(result, message)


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
            if self._operation == "folder":
                self._result = _show_folder_dialog(self._title, self._owner)
            else:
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


def _show_folder_dialog(title: str, owner: Any) -> str:
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    class_id = _guid("DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7")
    interface_id = _guid("D57C7288-D4AD-4768-BE02-9D969532D960")
    dialog_pointer = ctypes.c_void_p()
    create_instance = ole32.CoCreateInstance
    create_instance.argtypes = [
        ctypes.POINTER(_Guid),
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Guid),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    create_instance.restype = ctypes.c_long
    _check_hresult(
        create_instance(
            ctypes.byref(class_id),
            None,
            1,
            ctypes.byref(interface_id),
            ctypes.byref(dialog_pointer),
        ),
        "Could not create the Windows folder dialog.",
    )

    dialog = dialog_pointer
    try:
        get_options = _com_method(
            dialog,
            10,
            ctypes.c_long,
            [ctypes.POINTER(wintypes.DWORD)],
        )
        options = wintypes.DWORD()
        _check_hresult(
            get_options(dialog, ctypes.byref(options)),
            "Could not read Windows folder dialog options.",
        )
        set_options = _com_method(
            dialog,
            9,
            ctypes.c_long,
            [wintypes.DWORD],
        )
        _check_hresult(
            set_options(
                dialog,
                options.value
                | _FOS_PICKFOLDERS
                | _FOS_FORCEFILESYSTEM
                | _FOS_PATHMUSTEXIST,
            ),
            "Could not configure the Windows folder dialog.",
        )
        set_title = _com_method(
            dialog,
            17,
            ctypes.c_long,
            [wintypes.LPCWSTR],
        )
        _check_hresult(
            set_title(dialog, title),
            "Could not set the Windows folder dialog title.",
        )
        show = _com_method(
            dialog,
            3,
            ctypes.c_long,
            [wintypes.HWND],
        )
        result = show(dialog, owner)
        if result == -2147023673:  # HRESULT_FROM_WIN32(ERROR_CANCELLED)
            return ""
        _check_hresult(result, "Windows folder dialog failed.")

        shell_item = ctypes.c_void_p()
        get_result = _com_method(
            dialog,
            20,
            ctypes.c_long,
            [ctypes.POINTER(ctypes.c_void_p)],
        )
        _check_hresult(
            get_result(dialog, ctypes.byref(shell_item)),
            "Could not get the selected folder.",
        )
        try:
            path_pointer = ctypes.c_wchar_p()
            get_display_name = _com_method(
                shell_item,
                5,
                ctypes.c_long,
                [wintypes.DWORD, ctypes.POINTER(ctypes.c_wchar_p)],
            )
            _check_hresult(
                get_display_name(
                    shell_item,
                    _SIGDN_FILESYSPATH,
                    ctypes.byref(path_pointer),
                ),
                "Could not read the selected folder path.",
            )
            try:
                return path_pointer.value or ""
            finally:
                free = ole32.CoTaskMemFree
                free.argtypes = [ctypes.c_void_p]
                free.restype = None
                free(path_pointer)
        finally:
            release = _com_method(shell_item, 2, wintypes.ULONG, [])
            release(shell_item)
    finally:
        release_dialog = _com_method(dialog, 2, wintypes.ULONG, [])
        release_dialog(dialog)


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


def select_folder(title: str) -> Any:
    if not _is_windows():
        from imgui_bundle import portable_file_dialogs

        return portable_file_dialogs.select_folder(title)
    owner = _get_active_window()
    return _NativeDialog("folder", title, (), "", owner)
