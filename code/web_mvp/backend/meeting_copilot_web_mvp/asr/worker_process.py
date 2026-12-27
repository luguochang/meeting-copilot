"""Track the actual Python process behind Windows virtual-environment launchers."""
from __future__ import annotations

import os
import subprocess
import threading


def _windows_child(kernel, parent_pid):
    import ctypes as ct
    from ctypes import wintypes as wt

    class Entry(ct.Structure):
        _fields_ = [
            ("size", wt.DWORD), ("usage", wt.DWORD), ("pid", wt.DWORD), ("heap", ct.c_size_t),
            ("module", wt.DWORD), ("threads", wt.DWORD), ("parent", wt.DWORD),
            ("priority", wt.LONG), ("flags", wt.DWORD), ("image", wt.WCHAR * 260),
        ]

    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == wt.HANDLE(-1).value:
        return None
    entry = Entry()
    entry.size = ct.sizeof(entry)
    try:
        ok = kernel.Process32FirstW(wt.HANDLE(handle), ct.byref(entry))
        while ok:
            if entry.parent == parent_pid and entry.image.casefold() in {"python.exe", "pythonw.exe"}:
                return entry.pid
            ok = kernel.Process32NextW(wt.HANDLE(handle), ct.byref(entry))
        return None
    finally:
        kernel.CloseHandle(wt.HANDLE(handle))


class WorkerProcess(subprocess.Popen):
    """Hold a handle, never terminate a PID looked up at the time of shutdown."""

    def __init__(self, *args, **kwargs):
        self._child_handle = None
        self._reap_lock = threading.Lock()
        super().__init__(*args, **kwargs)

    def kill(self):
        # A launcher can time out before the worker reports ready. Capture its
        # child handle while the parent still exists, then reap both processes.
        with self._reap_lock:
            if self._child_handle is None and self.poll() is None:
                self._identify()
            super().kill()
            self._reap_child()

    def identify(self):
        with self._reap_lock:
            if self._child_handle is not None:
                return self._child_pid
            return self._identify()

    def _identify(self):
        if os.name != "nt":
            return self.pid
        import ctypes as ct
        from ctypes import wintypes as wt

        kernel = ct.WinDLL("kernel32", use_last_error=True)
        child = _windows_child(kernel, self.pid)
        if not child or self.poll() is not None:
            return self.pid
        kernel.OpenProcess.restype = wt.HANDLE
        handle = kernel.OpenProcess(0x00100001, False, child)  # SYNCHRONIZE | PROCESS_TERMINATE
        if handle:
            self._kernel = kernel
            self._child_pid = child
            self._child_handle = wt.HANDLE(handle)
        return child

    def reap_child(self):
        with self._reap_lock:
            self._reap_child()

    def _reap_child(self):
        handle = self._child_handle
        if handle is None:
            return
        kernel = self._kernel
        if kernel.WaitForSingleObject(handle, 1000) != 0:
            kernel.TerminateProcess(handle, 1)
            if kernel.WaitForSingleObject(handle, 3000) != 0:
                raise OSError("ASR child did not exit")
        kernel.CloseHandle(handle)
        self._child_handle = None
