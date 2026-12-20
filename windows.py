import ctypes
import os
import subprocess
from ctypes import wintypes as wt
from pathlib import Path


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD),
        ("heap", ctypes.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
        ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
        ("name", wt.WCHAR * 260),
    ]


def game_running():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = [wt.DWORD, wt.DWORD]
    snapshot.restype = wt.HANDLE
    first, following, close = kernel.Process32FirstW, kernel.Process32NextW, kernel.CloseHandle
    first.argtypes = following.argtypes = [wt.HANDLE, ctypes.POINTER(ProcessEntry)]
    close.argtypes = [wt.HANDLE]
    handle = snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        if not first(handle, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while True:
            if entry.name.casefold() in {"stardew valley.exe", "stardewmoddingapi.exe"}:
                return True
            if not following(handle, ctypes.byref(entry)):
                if ctypes.get_last_error() != 18:
                    raise ctypes.WinError(ctypes.get_last_error())
                return False
    finally:
        close(handle)


def ensure_released(path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE]
    open_file.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = open_file(str(path), 0x80000000, 0, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle(handle)


class Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wt.DWORD), ("type", wt.DWORD), ("target", wt.LPWSTR),
        ("comment", wt.LPWSTR), ("written", wt.FILETIME), ("size", wt.DWORD),
        ("blob", ctypes.POINTER(ctypes.c_ubyte)), ("persist", wt.DWORD),
        ("attribute_count", wt.DWORD), ("attributes", wt.LPVOID),
        ("alias", wt.LPWSTR), ("username", wt.LPWSTR),
    ]


def credentials(remote, token=None):
    target = "StardewSaveSync/" + remote.casefold()
    library = ctypes.WinDLL("advapi32", use_last_error=True)
    if token is not None:
        data = token.encode("utf-8")
        blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        entry = Credential(type=1, target=target, size=len(blob), blob=blob, persist=2,
                           username="x-access-token")
        library.CredWriteW.argtypes = [ctypes.POINTER(Credential), wt.DWORD]
        if not library.CredWriteW(ctypes.byref(entry), 0):
            raise ctypes.WinError(ctypes.get_last_error())
        return token
    entry = ctypes.POINTER(Credential)()
    library.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(type(entry))]
    library.CredFree.argtypes = [wt.LPVOID]
    if not library.CredReadW(target, 1, 0, ctypes.byref(entry)):
        if ctypes.get_last_error() == 1168:
            return ""
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(entry.contents.blob, entry.contents.size).decode("utf-8")
    finally:
        library.CredFree(entry)


def shortcut(executable, args="", workdir=None):
    script = """
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$desktop = $shell.SpecialFolders.Item('Desktop')
$link = $shell.CreateShortcut((Join-Path $desktop '星露谷存档同步.lnk'))
$link.TargetPath = $env:STARDEW_SHORTCUT_EXE
$link.Arguments = $env:STARDEW_SHORTCUT_ARGS
$link.WorkingDirectory = $env:STARDEW_SHORTCUT_DIR
$link.IconLocation = $env:STARDEW_SHORTCUT_ICON
$link.Save()
"""
    application_dir = Path(workdir or executable.parent)
    icon = application_dir / "stardew-sync.ico"
    env = dict(os.environ, STARDEW_SHORTCUT_EXE=str(executable), STARDEW_SHORTCUT_ARGS=args,
               STARDEW_SHORTCUT_DIR=str(application_dir),
               STARDEW_SHORTCUT_ICON=f"{icon if icon.is_file() else executable},0")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                   env=env, creationflags=NO_WINDOW, capture_output=True, check=True, timeout=15)
