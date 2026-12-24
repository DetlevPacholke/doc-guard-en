"""Limits for the scan process on Windows: memory cap, no survivors after an abort."""
from __future__ import annotations

import ctypes
import subprocess
import sys

from . import limits as L


def run(cmd: list[str], timeout: float, **kw) -> None:
    """Starts the process suspended, applies the limits and only then lets it run."""
    if sys.platform != "win32":
        subprocess.run(cmd, timeout=timeout, check=False, **kw)
        return
    job = _job()
    try:
        # Start suspended (0x4), otherwise the process could have children before the limits apply.
        with subprocess.Popen(cmd, creationflags=subprocess.CREATE_NO_WINDOW | 0x4, **kw) as p:
            try:
                handle = ctypes.c_void_p(int(p._handle))
                if not _k32.AssignProcessToJobObject(job, handle):
                    raise OSError("Scan process could not be isolated")
                if _nt.NtResumeProcess(handle):
                    raise OSError("Scan process could not be started")
                p.wait(timeout)
            except BaseException:
                _k32.TerminateJobObject(job, 1)
                p.kill()
                raise
    finally:
        _k32.CloseHandle(job)  # also ends everything that is still running


if sys.platform == "win32":
    from ctypes import wintypes as w

    _k32, _nt = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
    _k32.CreateJobObjectW.restype = ctypes.c_void_p
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _k32.TerminateJobObject.argtypes = [ctypes.c_void_p, w.UINT]
    _k32.CloseHandle.argtypes = [ctypes.c_void_p]
    _nt.NtResumeProcess.argtypes = [ctypes.c_void_p]
    _nt.NtResumeProcess.restype = ctypes.c_long

    class _Limits(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", w.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                    ("ActiveProcessLimit", w.DWORD), ("e", ctypes.c_size_t), ("f", w.DWORD), ("g", w.DWORD),
                    ("io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("h", ctypes.c_size_t), ("i", ctypes.c_size_t)]

    def _job():
        job = _k32.CreateJobObjectW(None, None)
        x = _Limits()
        x.LimitFlags = 0x2000 | 0x200 | 0x8 | 0x400  # kill on close, memory, process count, no error dialog
        x.ActiveProcessLimit = 3  # Python launcher of the virtual environment, Python, conhost
        x.JobMemoryLimit = L.MAX_WORKER_BYTES
        if not job or not _k32.SetInformationJobObject(job, 9, ctypes.byref(x), ctypes.sizeof(x)):
            raise OSError("Limits for the scan process could not be created")
        return job
