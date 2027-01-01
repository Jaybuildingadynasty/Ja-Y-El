# Fast Scraper

Needs Python 3.10 or newer.

    pip install -r requirements.txt
    python scraper.py https://example.com

Results go to `results.csv`, which opens in Excel or Google Sheets.

| Goal | Command |
|---|---|
| A whole site | `python scraper.py https://example.com --crawl --max-pages 200` |
| A list of pages | `python scraper.py --file urls.txt` |
| Specific details | `python scraper.py https://example.com --select price=.price` |
| JSON output | add `-o results.json` |
| Faster on one site | add `--per-site 20` |
| Gentler | add `--delay 1` |

Each page gives its title, description, headings, emails, phone numbers
(US/Canada style, plus any clickable number), links and text.

Limits: it reads the page's HTML, so content that only appears after JavaScript
runs is missed. It does not log in or get past CAPTCHAs, and it obeys robots.txt.
CSV cells are cut at 32,000 characters; JSON keeps everything.
