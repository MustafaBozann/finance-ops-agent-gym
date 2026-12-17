"""Copy the gym engine into the package (run from the repo root after changing gym/)."""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DST = Path(__file__).parent / "finops_gym" / "engine"
FILES = ["__init__.py", "core.py", "server.py", "tasks/__init__.py", "tasks/base.py", "tasks/ap_match.py",
         "tasks/cash_app.py", "tasks/payroll_audit.py", "tasks/stock_count.py"]

if __name__ == "__main__":
    shutil.rmtree(DST, ignore_errors=True)
    (DST / "tasks").mkdir(parents=True)
    for rel in FILES:
        shutil.copy(ROOT / "gym" / rel, DST / rel)
    print("copied", len(FILES), "files")
