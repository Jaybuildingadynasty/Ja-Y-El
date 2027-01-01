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

## Run it on GitHub as a web page

GitHub runs the scraper and publishes the results to a web page. **Anyone can see
the page**, so only titles, descriptions and addresses are published. Emails,
phone numbers and page text are left out.

One-time setup, once these files are on the `main` branch: open the repository's
**Settings > Pages** and set **Source** to **GitHub Actions**.

To scrape: open the **Actions** tab, choose **Scrape and publish**, click
**Run workflow**, enter the addresses and confirm. Each run replaces the previous
results. If no page can be scraped, the run fails and the old results stay up.

To scrape on a schedule, list the addresses in `sites.txt` and turn on the
`schedule` lines in `.github/workflows/scrape.yml`.
