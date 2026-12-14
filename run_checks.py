"""Run every check on one or more DWSIM files and print a summary."""
import sys
from collections import Counter
from simaudit.parser import load_dwsim
from simaudit.checks import run_all

for path in sys.argv[1:]:
    fs = load_dwsim(path)
    findings = run_all(fs)
    print(f"\n=== {fs.name[:70]}")
    print(f"Property package: {', '.join(fs.property_packages)} | compounds: {len(fs.compounds)} | "
          f"streams: {len(fs.streams)} | units: {len(fs.units)}")
    print("Summary:", dict(Counter(f.severity for f in findings)))
    for f in findings:
        if f.severity in ("critical", "warning"):
            print(f"  [{f.severity.upper():8}] {f.check:18} {f.target:14} {f.message}")
