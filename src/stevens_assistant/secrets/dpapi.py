"""Windows' data protection (DPAPI) for the current user, called through `ctypes` with no entropy, the
form the secrets folder keeps (Stevens project, `docs/design/secrets.md`)."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

# Fail rather than show a window: the core runs with no one at a prompt.
_UI_FORBIDDEN = 0x1


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


class Dpapi:
    """Protects bytes so that only this Windows user on this machine can read them back.

    Both calls raise `OSError` where Windows refuses, and on any other system.
    """

    def protect(self, plain: bytes) -> bytes:
        return _call("CryptProtectData", plain)

    def unprotect(self, blob: bytes) -> bytes:
        return _call("CryptUnprotectData", blob)


def _call(name: str, data: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("DPAPI is only on Windows")
    else:
        function = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
        # Both functions take the same seven arguments: the input, a description, the entropy, a
        # reserved pointer, a prompt structure, the flags and the output.
        function.argtypes = [
            ctypes.POINTER(_Blob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_Blob),
        ]
        function.restype = wintypes.BOOL
        local_free = ctypes.WinDLL("kernel32").LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p

        buffer = ctypes.create_string_buffer(data, len(data))
        given = _Blob(len(data), ctypes.addressof(buffer))
        made = _Blob()
        if not function(
            ctypes.byref(given), None, None, None, None, _UI_FORBIDDEN, ctypes.byref(made)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(made.data, made.size)
        finally:
            local_free(made.data)
