"""
Builds `src/hiva_cdi/data/loinc_2.82.csv` from the user's real LOINC Table Core download
(loinc.org, after their own free-account/click-through license — see hiva_cdi/data/NOTICE for
the required attribution). Projects the ~40-column raw table down to just what
`Icd10LoincTerminologyProvider` needs (code/display/status), not a full re-export of the table.

The overall LOINC release version ("2.82" as of this run) is read directly from the file's own
`VersionLastChanged` column (the highest value present) rather than hard-coded, so re-running this
script against a newer LOINC release picks up its real version automatically.
"""

import argparse
import csv
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[1] / "src" / "hiva_cdi" / "data"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--loinc-csv", required=True, type=Path, help="The real LOINC Table Core CSV (Loinc.csv)")
    args = parser.parse_args()

    rows = []
    versions: set[str] = set()
    with args.loinc_csv.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            code = row["LOINC_NUM"].strip()
            if not code:
                continue
            display = (row.get("LONG_COMMON_NAME") or "").strip() or (row.get("SHORTNAME") or "").strip()
            if not display:
                continue
            versions.add((row.get("VersionLastChanged") or "").strip())
            rows.append({"code": code, "display": display, "status": (row.get("STATUS") or "").strip()})

    version = max(
        (v for v in versions if v),
        key=lambda v: [int(part) if part.isdigit() else part for part in v.split(".")],
    )

    out_path = DATA_DIR / f"loinc_{version}.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["code", "display", "status"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {out_path} ({len(rows)} codes, LOINC release {version})")


if __name__ == "__main__":
    main()
