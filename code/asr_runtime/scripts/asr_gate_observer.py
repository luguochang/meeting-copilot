"""Local, read-only Windows job measurements for tools/asr_regression_gate.py."""
import ctypes as ct
from ctypes import wintypes as wt
import time

ENGINE = "/providers/asr/engine"


class Counters(ct.Structure):
    _fields_ = [("cb", wt.DWORD), ("faults", wt.DWORD)] + [
        (name, ct.c_size_t) for name in ("peak_ws", "ws", "peak_paged", "paged", "peak_pool", "pool",
                                        "pagefile", "peak_pagefile", "private")
    ]


def memory(pid):
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wt.HANDLE
    handle = kernel.OpenProcess(0x0410, False, pid)
    if not handle:
        return {"pid": pid, "exited": True}
    try:
        data = Counters()
        data.cb = ct.sizeof(data)
        if not ct.WinDLL("psapi").GetProcessMemoryInfo(wt.HANDLE(handle), ct.byref(data), data.cb):
            raise ct.WinError()
        name = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(name))
        kernel.QueryFullProcessImageNameW(wt.HANDLE(handle), 0, name, ct.byref(length))
        return {"pid": pid, "image": name.value.split(chr(92))[-1], "working_set_mib": round(data.ws / 2**20, 2),
                "private_commit_mib": round(data.private / 2**20, 2)}
    finally:
        kernel.CloseHandle(wt.HANDLE(handle))


def snapshot(web, job, report):
    state = web.get(ENGINE).raise_for_status().json()
    backend = {report["launcher_pid"], report["server_pid"]}
    all_processes = [memory(pid) for pid in job.pids() if pid not in backend]
    return {"engine": state, "console_hosts": [p for p in all_processes if p.get("image", "").lower() == "conhost.exe"], "server": memory(report["server_pid"]),
            "children": [p for p in all_processes if p.get("image", "").lower() != "conhost.exe"]}


def prepare(web, engine):
    started = time.monotonic()
    state = web.post(ENGINE + "/prepare").raise_for_status().json()
    while state["status"] == "preparing" and time.monotonic() - started < 65:
        time.sleep(.08)
        state = web.get(ENGINE).raise_for_status().json()
    if state["status"] != "ready" or state["actual_engine"] != engine:
        raise RuntimeError(state["message"])
    return {"elapsed_s": time.monotonic() - started, **state}


def wait_for_release(web, job, report):
    started = time.monotonic()
    while time.monotonic() - started < 35:
        result = snapshot(web, job, report)
        if result["engine"]["released"] and not result["engine"]["process_running"] and not result["children"]:
            return {**result, "elapsed_s": time.monotonic() - started}
        time.sleep(.2)
    raise RuntimeError(f"空闲释放失败 {result}")


def check_lifecycle(report):
    idle = report["idle"]
    if idle["children"] or idle["server"]["working_set_mib"] >= 150 or report["prewarmed"]:
        return False
    for mode in ("llm_only", "local_and_llm"):
        data = report[mode]
        if data["after_release"]["children"] or not data["during"]["engine"]["active_sessions"]:
            return False
        if report["engine"] == "sherpa_xasr_960":
            observed = data["during"]["engine"]
            if observed.get("torch_loaded") is not False or observed.get("funasr_loaded") is not False:
                return False
            if mode == "llm_only":
                rows = [p for p in data["during"]["children"] if p["pid"] == observed["pid"]]
                if not rows or rows[0]["private_commit_mib"] > 1024:
                    return False
    return True
