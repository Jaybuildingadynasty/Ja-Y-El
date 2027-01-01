#!/usr/bin/env python3
"""Fast website scraper: fetches many pages at once, saves CSV or JSON.

  python scraper.py https://example.com
  python scraper.py https://example.com --crawl --max-pages 200
  python scraper.py --file urls.txt -o results.json
  python scraper.py https://shop.example --select price=.price --select name=h1
"""
import argparse
import asyncio
import csv
import json
import re
import sys
import time
from urllib.parse import unquote, urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import aiohttp
from selectolax.lexbor import LexborHTMLParser as HTMLParser

AGENT = "FastScraper/1.0"
MAX_BYTES = 10_000_000
MAX_REDIRECTS = 5
RETRY_STATUS = {429, 500, 502, 503, 504}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
PHONE = re.compile(r"(?<![\w.-])(?:\+?1[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])")
META_CHARSET = re.compile(rb"<meta[^>]+charset=[\"']?([\w-]+)", re.I)
SKIP_EXT = re.compile(r"\.(?:jpe?g|png|gif|webp|svg|ico|pdf|zip|gz|mp[34]|mov|avi|css|js|woff2?|exe|dmg)$", re.I)


class Skip(Exception):
    """The page was deliberately not scraped."""


def clean_url(url):
    url = urldefrag(url.strip())[0]
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"not a web address: {url}")
    return parts._replace(netloc=parts.netloc.lower(), path=parts.path or "/").geturl()


def origin(url):
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def site(url):
    return urlsplit(url).netloc.removeprefix("www.")


def decode(body, charset):
    if not charset:
        found = META_CHARSET.search(body[:4096])
        charset = found.group(1).decode() if found else "utf-8"
    try:
        return body.decode(charset, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def unique(items):
    return list(dict.fromkeys(items))


def extract(html, url, selectors):
    """Return (data, links) for one page."""
    tree = HTMLParser(html)

    def attr(css, name):
        node = tree.css_first(css)
        return ((node.attributes.get(name) or "").strip()) if node else ""

    base = urljoin(url, attr("base[href]", "href"))
    links, emails, phones = [], [], []
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if href.lower().startswith("mailto:"):
            emails += EMAIL.findall(unquote(href[7:].split("?")[0]))
        elif href.lower().startswith("tel:"):
            phones.append(unquote(href[4:]).strip())
        else:
            try:
                links.append(clean_url(urljoin(base, href)))
            except ValueError:
                pass
    title = tree.css_first("head title") or tree.css_first("title")
    data = {
        "title": title.text(strip=True) if title else "",
        "description": attr('meta[name="description"]', "content")
        or attr('meta[property="og:description"]', "content"),
        "headings": [t for n in tree.css("h1, h2") if (t := " ".join(n.text(separator=" ").split()))],
    }
    for name, css in selectors.items():
        data[name] = [" ".join(n.text(separator=" ").split()) for n in tree.css(css)]
    tree.strip_tags(["script", "style", "noscript", "template"])
    text = " ".join(tree.body.text(separator=" ").split()) if tree.body else ""
    data["emails"] = unique(emails + EMAIL.findall(text))
    data["phones"] = unique(phones + PHONE.findall(text))
    data["links"] = unique(links)
    data["text"] = text
    return data, data["links"]


class Host:
    """Per-site limits, so one site is never flooded."""

    def __init__(self, limit, delay):
        self.slots = asyncio.Semaphore(limit)
        self.lock = asyncio.Lock()
        self.robots_lock = asyncio.Lock()
        self.robots = None
        self.delay = delay
        self.next_at = 0.0

    async def wait_turn(self):
        async with self.lock:
            while (pause := self.next_at - time.monotonic()) > 0:
                await asyncio.sleep(pause)
            self.next_at = time.monotonic() + self.delay

    def back_off(self, seconds):
        self.next_at = max(self.next_at, time.monotonic() + seconds)


class Scraper:
    def __init__(self, args, selectors):
        self.args, self.selectors = args, selectors
        self.hosts, self.seen, self.results = {}, set(), []
        self.queue = asyncio.Queue()

    def host(self, url):
        key = origin(url)
        if key not in self.hosts:
            self.hosts[key] = Host(self.args.per_site, self.args.delay)
        return self.hosts[key]

    def add(self, url, depth, home):
        if url not in self.seen and len(self.seen) < self.args.max_pages:
            self.seen.add(url)
            self.queue.put_nowait((url, depth, home))

    async def check_robots(self, url):
        host = self.host(url)
        async with host.robots_lock:
            if host.robots is None:
                rules = RobotFileParser()
                try:
                    async with self.session.get(origin(url) + "/robots.txt") as r:
                        if r.status >= 500 or r.status == 429:
                            rules.disallow_all = True
                        elif r.status >= 400:
                            rules.allow_all = True
                        else:
                            raw = await r.content.read(500_000)
                            rules.parse(raw.decode("utf-8", "replace").splitlines())
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    # Site unreachable: let the page request report the real error.
                    rules.allow_all = True
                if not rules.allow_all and not rules.disallow_all:
                    host.delay = max(host.delay, float(rules.crawl_delay(AGENT) or 0))
                host.robots = rules
        if not host.robots.can_fetch(AGENT, url):
            raise Skip("blocked by the site's robots.txt")

    async def request(self, url):
        """One request. Returns (status, redirect target, html, retry-after)."""
        host = self.host(url)
        async with host.slots:
            await host.wait_turn()
            async with self.session.get(url, allow_redirects=False) as r:
                if r.status in (301, 302, 303, 307, 308) and "Location" in r.headers:
                    return r.status, clean_url(urljoin(url, r.headers["Location"])), "", None
                if r.status >= 400:
                    return r.status, None, "", r.headers.get("Retry-After")
                if r.content_type not in ("text/html", "application/xhtml+xml"):
                    raise Skip(f"not a web page ({r.content_type})")
                body = bytearray()
                async for chunk in r.content.iter_chunked(65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise Skip("page is over 10 MB")
                return r.status, None, decode(bytes(body), r.charset), None

    async def fetch(self, url):
        """Fetch with redirects and retries. Returns (final url, status, html)."""
        redirects = attempt = 0
        while True:
            await self.check_robots(url)
            try:
                status, target, html, retry_after = await self.request(url)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt >= self.args.retries:
                    raise
                status, target, html, retry_after = 0, None, "", None
            if target:
                redirects += 1
                if redirects > MAX_REDIRECTS:
                    raise Skip("too many redirects")
                url = target
            elif (status == 0 or status in RETRY_STATUS) and attempt < self.args.retries:
                pause = int(retry_after) if (retry_after or "").isdigit() else 2 ** attempt
                if pause > 60:
                    raise Skip(f"HTTP {status}: site asked to wait {pause}s")
                attempt += 1
                if status in (429, 503):
                    self.host(url).back_off(pause)
                await asyncio.sleep(pause)
            else:
                return url, status, html

    async def scrape(self, url, depth, home):
        row = {"url": url, "final_url": "", "status": "", "error": ""}
        try:
            final, status, html = await self.fetch(url)
            row.update(final_url=final, status=status)
            if status >= 400:
                row["error"] = f"HTTP {status}"
            else:
                if final != url:
                    if final in self.seen:
                        raise Skip("redirects to a page already covered")
                    self.seen.add(final)
                data, links = extract(html, final, self.selectors)
                row.update(data)
                if self.args.crawl and depth < self.args.depth:
                    # A starting address may redirect to its real home.
                    home = site(final) if depth == 0 else home
                    if site(final) == home:
                        for link in links:
                            if site(link) == home and not SKIP_EXT.search(urlsplit(link).path):
                                self.add(link, depth + 1, home)
        except Skip as e:
            row["error"] = f"skipped: {e}"
        except asyncio.TimeoutError:
            row["error"] = "timed out"
        except Exception as e:  # one bad page must not stop the run
            row["error"] = f"{type(e).__name__}: {e}"
        self.results.append(row)
        if len(self.results) % 25 == 0:
            print(f"  {len(self.results)} pages done, {self.queue.qsize()} waiting", file=sys.stderr)

    async def worker(self):
        while True:
            job = await self.queue.get()
            try:
                await self.scrape(*job)
            finally:
                self.queue.task_done()

    async def run(self, urls):
        for url in urls:
            self.add(url, 0, site(url))
        async with aiohttp.ClientSession(
            headers={"User-Agent": AGENT},
            timeout=aiohttp.ClientTimeout(total=self.args.timeout),
            connector=aiohttp.TCPConnector(limit=self.args.concurrency),
            trust_env=True,
        ) as self.session:
            workers = [asyncio.create_task(self.worker()) for _ in range(self.args.concurrency)]
            try:
                await self.queue.join()
            finally:
                for w in workers:
                    w.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
        return self.results


def cell(value):
    """Flatten for CSV, and stop spreadsheets running scraped text as formulas."""
    text = " | ".join(value) if isinstance(value, list) else str(value)
    text = text[:32000]  # Excel's limit is 32,767 characters per cell
    if text[:1] in ("=", "@", "\t", "\r") or (text[:1] in "+-" and re.search(r"[^\d\s().|+-]", text)):
        text = "'" + text
    return text


def save(rows, path, selectors):
    if path.lower().endswith(".json"):
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        return
    fields = ["url", "final_url", "status", "error", "title", "description", "headings",
              *selectors, "emails", "phones", "links", "text"]
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        out = csv.DictWriter(f, fields)
        out.writeheader()
        for row in rows:
            out.writerow({k: cell(row.get(k, "")) for k in fields})


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return number


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("urls", nargs="*", help="web addresses to scrape")
    p.add_argument("--file", help="text file with one web address per line")
    p.add_argument("-o", "--output", default="results.csv", help="results file, .csv or .json")
    p.add_argument("--crawl", action="store_true", help="also follow links within the same site")
    p.add_argument("--depth", type=positive, default=3, help="how many links deep to crawl (default 3)")
    p.add_argument("--max-pages", type=positive, help="most pages to fetch (default 100 when crawling)")
    p.add_argument("--select", action="append", default=[], metavar="NAME=CSS", help="extra column to collect")
    p.add_argument("--concurrency", type=positive, default=50, help="pages at once overall (default 50)")
    p.add_argument("--per-site", type=positive, default=8, help="pages at once per site (default 8)")
    p.add_argument("--delay", type=float, default=0, help="seconds between requests to one site")
    p.add_argument("--timeout", type=float, default=20, help="seconds before giving up on a page")
    p.add_argument("--retries", type=int, default=2, help="retries for temporary failures")
    args = p.parse_args()

    selectors = {}
    reserved = {"url", "final_url", "status", "error", "title", "description", "headings",
                "emails", "phones", "links", "text"}
    for item in args.select:
        name, _, css = item.partition("=")
        if not name or not css or name in reserved:
            p.error(f"--select needs NAME=CSS with a name not already in use, got: {item}")
        try:
            HTMLParser("<p></p>").css(css)
        except Exception:
            p.error(f"invalid CSS selector: {css}")
        selectors[name] = css

    raw = list(args.urls)
    if args.file:
        try:
            with open(args.file, encoding="utf-8-sig") as f:
                raw += [s for line in f if (s := line.strip()) and not s.startswith("#")]
        except OSError as e:
            p.error(str(e))
    try:
        urls = unique(clean_url(u) for u in raw)
    except ValueError as e:
        p.error(str(e))
    if not urls:
        p.error("give at least one web address, or --file")
    if args.max_pages is None:
        args.max_pages = max(100, len(urls)) if args.crawl else len(urls)

    started = time.monotonic()
    scraper = Scraper(args, selectors)
    try:
        asyncio.run(scraper.run(urls))
    except KeyboardInterrupt:
        print("Stopped early; saving what was collected.", file=sys.stderr)
    took = time.monotonic() - started
    rows = scraper.results
    save(rows, args.output, selectors)
    failed = sum(bool(r["error"]) for r in rows)
    print(f"{len(rows)} pages in {took:.1f}s ({len(rows) / max(took, 0.001):.0f}/s), "
          f"{failed} skipped or failed. Saved to {args.output}")


if __name__ == "__main__":
    main()
