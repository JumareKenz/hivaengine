"""
Builds `src/hiva_cdi/data/{icd10cm,icd10pcs}_2026.csv` from CMS/CDC's own public-domain
"order file" ZIPs — the real, official FY2026 code lists, not a hand-curated sample.

Both files use the identical fixed-width order-file format (confirmed byte-for-byte against the
real downloaded files before writing this script, not assumed from documentation): columns
0-4 are an order number, 6-12 the code (space-padded), 14 a HIPAA-billable flag ('1'/'0'), 16-75
a short description, 77+ the long description.

Sources (public domain, no account/license needed):
  ICD-10-CM: https://ftp.cdc.gov/pub/health_statistics/nchs/publications/ICD10CM/2026/icd10cm-Code%20Descriptions-2026.zip
             -> icd10cm-order-2026.txt
  ICD-10-PCS: https://www.cms.gov/files/zip/april-1-2026-icd-10-pcs-order-file-long-abbreviated-titles.zip
             -> icd10pcs_order_2026.txt

Re-run this script (with the two order files as arguments) whenever CMS publishes a new fiscal
year's update — the checked-in CSVs are a build artifact of this script, not hand-maintained.
"""

import argparse
import csv
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[1] / "src" / "hiva_cdi" / "data"


def parse_order_file(path: Path) -> list[dict[str, str]]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            code = line[6:13].strip()
            billable = line[14] == "1"
            short_desc = line[16:76].strip()
            long_desc = line[77:].rstrip("\n").strip()
            rows.append(
                {"code": code, "short_desc": short_desc, "long_desc": long_desc or short_desc, "billable": str(billable)}
            )
    return rows


def write_csv(rows: list[dict[str, str]], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["code", "short_desc", "long_desc", "billable"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {out_path} ({len(rows)} codes)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--icd10cm-order-file", required=True, type=Path)
    parser.add_argument("--icd10pcs-order-file", required=True, type=Path)
    args = parser.parse_args()

    write_csv(parse_order_file(args.icd10cm_order_file), DATA_DIR / "icd10cm_2026.csv")
    write_csv(parse_order_file(args.icd10pcs_order_file), DATA_DIR / "icd10pcs_2026.csv")


if __name__ == "__main__":
    main()
