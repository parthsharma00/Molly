"""Sign-in details, kept in Windows Credential Manager and never in Molly's own files, logs or database."""
from __future__ import annotations

import ctypes
import hashlib
from ctypes import wintypes

from .config import data_dir

LIMIT = 2560  # bytes Windows allows for one entry


class _Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD), ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD), ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD), ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR), ("UserName", wintypes.LPWSTR)]


_api = ctypes.WinDLL("advapi32", use_last_error=True)
_api.CredWriteW.argtypes = [ctypes.POINTER(_Credential), wintypes.DWORD]
_api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(_Credential))]
_api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
_api.CredFree.argtypes = [ctypes.c_void_p]
_GENERIC, _THIS_COMPUTER, _NOT_FOUND = 1, 2, 1168


def _target(name: str) -> str:
    """Each data folder has its own, so a test copy never sees the real ones."""
    return f"Molly/{hashlib.sha256(str(data_dir().resolve()).lower().encode()).hexdigest()[:12]}/{name}"


def save(name: str, value: str) -> None:
    data = value.encode("utf-8")
    if len(data) > LIMIT:
        raise ValueError("That is too long to be stored safely.")
    blob = ctypes.create_string_buffer(data, len(data))
    entry = _Credential(Type=_GENERIC, TargetName=_target(name), CredentialBlobSize=len(data), Persist=_THIS_COMPUTER, UserName="Molly",
                        CredentialBlob=ctypes.cast(blob, ctypes.POINTER(ctypes.c_char)))
    if not _api.CredWriteW(ctypes.byref(entry), 0):
        raise OSError(ctypes.get_last_error(), "Windows could not store the sign-in details")


def load(name: str) -> str | None:
    found = ctypes.POINTER(_Credential)()
    if not _api.CredReadW(_target(name), _GENERIC, 0, ctypes.byref(found)):
        if ctypes.get_last_error() == _NOT_FOUND:
            return None
        raise OSError(ctypes.get_last_error(), "Windows could not read the sign-in details")
    try:
        return ctypes.string_at(found.contents.CredentialBlob, found.contents.CredentialBlobSize).decode("utf-8")
    finally:
        _api.CredFree(found)


def delete(name: str) -> None:
    _api.CredDeleteW(_target(name), _GENERIC, 0)
