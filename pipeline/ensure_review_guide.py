#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from review_guides import write_review_guide


def main() -> None:
    ap = argparse.ArgumentParser(description="Create the companion Markdown guide for a CTIpedia XLSX review/report.")
    ap.add_argument("--xlsx", required=True)
    ap.add_argument("--step-id")
    ap.add_argument("--next-step")
    ap.add_argument("--description")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    xlsx = Path(args.xlsx)
    if not xlsx.exists():
        raise FileNotFoundError(xlsx)
    guide = write_review_guide(
        xlsx,
        step_id=args.step_id,
        next_step=args.next_step,
        description=args.description,
        force=args.force,
    )
    print(str(guide.resolve()))


if __name__ == "__main__":
    main()
