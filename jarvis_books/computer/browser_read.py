"""Reads web pages and searches in a real browser, for sites that turn away plain requests.

Reddit answers Jarvis's plain page requests with 403 or a JavaScript check, and search engines start limiting a
home computer that searches all day. A real browser (the installed Microsoft Edge on Windows, driven by Playwright,
which Jarvis already uses for YouTube) runs the page's JavaScript the way a person's browser does, so those pages
open. Every request the page makes is checked to be on the internet, never this computer or the home network."""
from __future__ import annotations

import html
import logging
import sys
import threading
from typing import Callable, Optional
from urllib.parse import quote_plus, urljoin, urlparse

from jarvis_books.computer.web import BROWSER_UA, NotFound, _bing_target, _public

log = logging.getLogger(__name__)

LOAD_TIMEOUT_MS = 30_000
SETTLE_MS = 6_000  # longest wait for the page's own requests to finish after it loads
MAX_TEXT = 15_000
MAX_HOPS = 5  # redirects followed for one request
SEARCH_URL = "https://www.bing.com/search?q={q}&setlang=en&cc=US&adlt=strict"
_RESULTS_JS = """() => [...document.querySelectorAll('li.b_algo')].map(li => {
  const a = li.querySelector('h2 a'); const p = li.querySelector('p');
  return a ? {title: a.innerText, url: a.href, snippet: p ? p.innerText : ''} : null}).filter(Boolean)"""


class BrowserError(NotFound):
    pass


class BrowserReader:
    """One hidden browser per page or search, one at a time (Playwright's browser belongs to the thread that
    started it, and the laptop has 2 cores)."""

    def __init__(self, check_address: Callable[[str], str] = _public, launch: Optional[dict] = None,
                 load_timeout_ms: int = LOAD_TIMEOUT_MS, settle_ms: int = SETTLE_MS):
        self.check = check_address
        # Edge is signed by Microsoft and already installed, so Smart App Control allows it and nothing is downloaded
        self.launch = launch if launch is not None else ({"channel": "msedge"} if sys.platform == "win32" else {})
        self.load_timeout_ms, self.settle_ms = load_timeout_ms, settle_ms
        self.search_url = SEARCH_URL
        self._lock = threading.Lock()

    def unavailable(self) -> Optional[str]:
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError:
            return "the Playwright package is missing; reinstall Jarvis"
        return None

    def read(self, url: str, max_chars: int = MAX_TEXT) -> dict:
        """The page's title and visible text after its JavaScript ran."""
        self.check(url)
        return self._with_page(url, lambda page: self._text(page, max_chars))

    def search(self, query: str, limit: int = 8) -> list[dict]:
        """Bing's results for the query, read from the page a person would see."""
        url = self.search_url.format(q=quote_plus(query))

        def results(page) -> list[dict]:
            found = []
            for r in page.evaluate(_RESULTS_JS) or []:
                href = _bing_target(html.unescape(str(r.get("url") or "")))
                if href.startswith(("http://", "https://")):
                    found.append({"title": str(r.get("title") or "").strip(), "url": href,
                                  "snippet": str(r.get("snippet") or "").strip()})
                if len(found) >= limit:
                    break
            return found
        return self._with_page(url, results)

    # ---- the browser ----------------------------------------------------------------------------------
    def _allowed(self, url: str, hosts: dict) -> bool:
        """Only internet addresses (each host looked up once per page); data: and blob: stay inside the page."""
        u = urlparse(url)
        if u.scheme in ("data", "blob"):
            return True
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        if u.hostname not in hosts:
            try:
                self.check(url)
                hosts[u.hostname] = True
            except (ValueError, NotFound):
                hosts[u.hostname] = False
        return hosts[u.hostname]

    def _guard(self, route, hosts: dict, hops: list) -> None:
        """Checks every request and every redirect it gets. Playwright doesn't route redirect hops, so they are
        fetched here one at a time: a page's redirect is handed back (in `hops`) for the page to open after its
        check, and a picture's or script's is followed here."""
        from playwright.sync_api import Error as PlaywrightError
        request = route.request
        url = request.url
        if not self._allowed(url, hosts):
            route.abort()
            return
        for _ in range(MAX_HOPS + 1):
            try:
                response = route.fetch(url=url, max_redirects=0)
            except PlaywrightError:
                route.abort()
                return
            target = response.headers.get("location")
            if not (300 <= response.status < 400 and target):
                route.fulfill(response=response)
                return
            url = urljoin(url, target)
            if not self._allowed(url, hosts):
                route.abort()
                return
            if request.is_navigation_request() and request.frame.parent_frame is None:
                hops.append(url)
                route.fulfill(status=200, content_type="text/html", body="")  # an empty stop, not an error page
                return
        route.abort()

    def _with_page(self, url: str, use):
        why = self.unavailable()
        if why:
            raise BrowserError(why)
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
        with self._lock:
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True, **self.launch)
                    try:
                        context = browser.new_context(user_agent=BROWSER_UA, locale="en-US",
                                                      viewport={"width": 1280, "height": 900})
                        hosts: dict = {}
                        hops: list = []
                        context.route("**/*", lambda route: self._guard(route, hosts, hops))
                        page = context.new_page()
                        page.set_default_timeout(self.load_timeout_ms)
                        response = self._open(page, url, hops)
                        try:
                            page.wait_for_load_state("networkidle", timeout=self.settle_ms)
                        except PlaywrightError:
                            pass  # pages that keep loading (ads, live updates) are read as they are
                        if response is not None and response.status in (404, 410):
                            raise NotFound(f"not found: {url}")
                        if response is not None and response.status >= 400:
                            host = urlparse(url).hostname
                            raise BrowserError(f"{host} answered {response.status} in the browser too")
                        if not self._allowed(page.url, hosts):
                            raise BrowserError("the page moved to an address that isn't on the internet")
                        return use(page)
                    finally:
                        browser.close()
            except (NotFound, ValueError):
                raise
            except PlaywrightError as exc:
                first = (str(exc).strip().splitlines() or ["the browser stopped"])[0][:200]
                log.info("browser read of %s failed: %s", urlparse(url).hostname, first)
                raise BrowserError(f"the browser couldn't open {urlparse(url).hostname}: {first}") from None

    @staticmethod
    def _open(page, url: str, hops: list):
        """Opens the page, following its (already checked) redirects."""
        for _ in range(MAX_HOPS + 1):
            hops.clear()
            response = page.goto(url, wait_until="domcontentloaded")
            if not hops:
                return response
            url = hops[-1]
        raise BrowserError("the page redirected too many times")

    @staticmethod
    def _text(page, max_chars: int) -> dict:
        text = page.inner_text("body") if page.query_selector("body") else ""
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        return {"url": page.url, "title": (page.title() or "").strip(), "text": text[:max_chars],
                "more": len(text) > max_chars, "browser": True}
