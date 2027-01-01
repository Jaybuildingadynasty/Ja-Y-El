#!/usr/bin/env python3
"""Turn scraper results into files that are safe to put on a public web page.

  python publish.py raw.json site

Only the title, description and address of each page are published. Emails,
phone numbers and full page text are left out.
"""
import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from scraper import EMAIL, PHONE, cell


def public_text(value, limit):
    text = PHONE.sub("[phone removed]", EMAIL.sub("[email removed]", value or ""))
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: python publish.py RESULTS.json FOLDER")
    rows = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    pages = [
        {
            "title": public_text(r.get("title"), 300),
            "description": public_text(r.get("description"), 600),
            "url": r["final_url"] or r["url"],
            "error": r["error"],
        }
        for r in rows
    ]
    good = [p for p in pages if not p["error"]]
    if not good:
        for p in pages[:10]:
            print(f"{p['url']}: {p['error']}", file=sys.stderr)
        sys.exit("No page could be scraped, so the published results were left as they were.")

    out = Path(sys.argv[2])
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    data = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "repository": repo,
        "pages": pages,
    }
    (out / "results.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with open(out / "results.csv", "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["title", "description", "url"])
        writer.writerows([cell(p["title"]), cell(p["description"]), cell(p["url"])] for p in good)
    print(f"Publishing {len(good)} pages; {len(pages) - len(good)} skipped or failed.")


if __name__ == "__main__":
    main()
