"""The machine check setup runs first, with the standard library only."""

import os
import platform
import subprocess
import sys
from pathlib import Path

TOO_SMALL = "Setup requires at least 16 GB of RAM; this machine has less."


def memory_sufficient(total_bytes: int) -> bool:
    return total_bytes >= 16 * 1024**3


def total_memory() -> int:
    if platform.system() == "Darwin":
        return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True))
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemTotal:"):
            return int(line.split()[1]) * 1024
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def memory_check(total_bytes: int) -> int:
    if not memory_sufficient(total_bytes):
        print(TOO_SMALL, file=sys.stderr)
        return 1
    print("Memory: OK (at least 16 GB)")
    return 0
