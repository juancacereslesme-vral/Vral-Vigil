# SPDX-License-Identifier: AGPL-3.0-only
import os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
CALIBRATE = os.path.join(HERE, "..", "src", "calibrate.py")

def _run_calibrate(csv_content: str):
    with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
        f.write(csv_content)
        path = f.name
    try:
        return subprocess.run([sys.executable, CALIBRATE, path], capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(path)

def test_csv_too_many_rows():
    csv = "\n".join("0.1,0.2" for _ in range(100_001))
    r = _run_calibrate(csv)
    assert r.returncode != 0

def test_csv_too_many_columns():
    row = ",".join("0.1" for _ in range(65))
    csv = "\n".join(row for _ in range(10))
    r = _run_calibrate(csv)
    assert r.returncode != 0

def test_csv_nan():
    r = _run_calibrate("\n".join(["0.1,0.2", "NaN,0.3", "0.2,0.1"]))
    assert r.returncode != 0

def test_csv_malformed():
    r = _run_calibrate("esto,no,es\nun,csv,numerico\n")
    assert r.returncode != 0

if __name__ == "__main__":
    test_csv_too_many_rows(); print("test_csv_too_many_rows: OK")
    test_csv_too_many_columns(); print("test_csv_too_many_columns: OK")
    test_csv_nan(); print("test_csv_nan: OK")
    test_csv_malformed(); print("test_csv_malformed: OK")
