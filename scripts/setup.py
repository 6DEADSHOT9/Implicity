import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api" / "src"))

if __name__ == "__main__":
    if sys.argv[1:] == ["--check-memory"]:
        # Before anything is installed, so import only the standard-library module.
        from implicity_api.machine import memory_check, total_memory

        raise SystemExit(memory_check(total_memory()))
    from implicity_api.setup import main

    raise SystemExit(main())
