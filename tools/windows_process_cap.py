"""Windows Job Object process commit limit for the baseline supervisor."""

from contextlib import contextmanager
import ctypes as c
from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR


class BasicLimits(c.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", c.c_int64),
        ("PerJobUserTimeLimit", c.c_int64),
        ("LimitFlags", DWORD),
        ("MinimumWorkingSetSize", c.c_size_t),
        ("MaximumWorkingSetSize", c.c_size_t),
        ("ActiveProcessLimit", DWORD),
        ("Affinity", c.c_size_t),
        ("PriorityClass", DWORD),
        ("SchedulingClass", DWORD),
    ]


class ExtendedLimits(c.Structure):
    _fields_ = [
        ("BasicLimitInformation", BasicLimits),
        ("IoInfo", c.c_uint64 * 6),
        ("ProcessMemoryLimit", c.c_size_t),
        ("JobMemoryLimit", c.c_size_t),
        ("PeakProcessMemoryUsed", c.c_size_t),
        ("PeakJobMemoryUsed", c.c_size_t),
    ]


def checked(result, function, args):
    if not result:
        raise c.WinError(c.get_last_error())
    return result


kernel = c.WinDLL("kernel32", use_last_error=True)
for api, result, params in (
    (kernel.CreateJobObjectW, HANDLE, [c.c_void_p, LPCWSTR]),
    (kernel.SetInformationJobObject, BOOL, [HANDLE, c.c_int, c.POINTER(ExtendedLimits), DWORD]),
    (kernel.OpenProcess, HANDLE, [DWORD, BOOL, DWORD]),
    (kernel.AssignProcessToJobObject, BOOL, [HANDLE, HANDLE]),
    (kernel.CloseHandle, BOOL, [HANDLE]),
):
    api.argtypes = params
    api.restype = result
    api.errcheck = checked


@contextmanager
def process_cap(pid, limit):
    """Hold the job until the child exits. Assignment failures abort the run."""
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits.ProcessMemoryLimit = limit
    if limit <= 0 or limit != limits.ProcessMemoryLimit:
        raise ValueError("process cap must fit a positive SIZE_T")
    job = kernel.CreateJobObjectW(None, None)
    try:
        kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits))
        process = kernel.OpenProcess(0x100 | 0x1, False, pid)  # SET_QUOTA | TERMINATE
        try:
            kernel.AssignProcessToJobObject(job, process)
        finally:
            kernel.CloseHandle(process)
        yield
    finally:
        kernel.CloseHandle(job)
