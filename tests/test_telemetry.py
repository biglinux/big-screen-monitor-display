"""Telemetry sampling checked against psutil on the running system."""

import os
import subprocess
import sys

import psutil

from bsmd import telemetry


def test_process_list_matches_psutil(tmp_path, monkeypatch):
    # A name only this run uses, and no cut at the busiest: other suites may be keeping the machine busy.
    program = tmp_path / f"bsm-{os.getpid()}"
    program.symlink_to(sys.executable)
    monkeypatch.setattr(telemetry.heapq, "nlargest", lambda _n, items, key: sorted(items, key=key, reverse=True))
    busy = subprocess.Popen([str(program), "-c", "while True: pass"])
    try:
        collector = telemetry.Collector()
        process = psutil.Process(busy.pid)
        process.cpu_percent(None)
        collector._sample_processes()
        try:
            busy.wait(1.0)
        except subprocess.TimeoutExpired:
            pass
        expected, memory = process.cpu_percent(None), process.memory_percent()
        collector._sample_processes()
        procs = telemetry.SYSTEM_STATS["procs"]
        (entry,) = [p for p in procs if p["name"] == program.name]
        assert abs(entry["cpu_percent"] - expected) <= 0.15 * expected + 2
        assert abs(entry["memory_percent"] - memory) <= 0.1 * memory
    finally:
        busy.kill()
        busy.wait()
    assert abs(telemetry.SYSTEM_STATS["proc_count"] - len(psutil.pids())) <= 60
    loads = [p["cpu_percent"] for p in procs]
    assert loads == sorted(loads, reverse=True)
    sizes = [p["memory_percent"] for p in telemetry.SYSTEM_STATS["procs_mem"]]
    assert sizes == sorted(sizes, reverse=True)


def test_process_names_longer_than_the_kernel_keeps(tmp_path):
    program = tmp_path / "bsm-long-named-program"
    program.symlink_to("/usr/bin/sleep")
    child = subprocess.Popen([str(program), "30"])
    try:
        assert psutil.Process(child.pid).name() == program.name
        assert telemetry._process_name(child.pid, program.name[:15].encode()) == program.name
    finally:
        child.kill()
        child.wait()
