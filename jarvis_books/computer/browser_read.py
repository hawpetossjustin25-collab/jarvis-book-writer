"""Reads web pages and searches in a real browser, for sites that turn away plain requests.

Reddit answers Jarvis's plain page requests with 403 or a JavaScript check, and search engines start limiting a
home computer that searches all day. A real browser (the installed Microsoft Edge on Windows, driven by Playwright,
which Jarvis already uses for YouTube) runs the page's JavaScript the way a person's browser does, so those pages
open. The browser reaches the web only through `Gate`, a proxy on this computer that connects to internet addresses
only, so nothing a page does (redirects, frames, workers, scripts) reaches this computer or the home network."""
from __future__ import annotations

import html
import logging
import selectors
import socket
import socketserver
import sys
import threading
from typing import Callable, Optional
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlsplit, urlunsplit

from jarvis_books.computer.web import BROWSER_UA, NotFound, _bing_target, _public, public_addresses

log = logging.getLogger(__name__)

LOAD_TIMEOUT_MS = 30_000
SETTLE_MS = 6_000  # longest wait for the page's own requests to finish after it loads
MAX_TEXT = 15_000
MAX_HEAD = 64 * 1024  # a request's first line and headers
IDLE_S = 60.0  # a quiet connection through the gate is closed
CONNECT_S = 8.0  # an address that doesn't answer this fast gives way to the next one
# Search pages read in the browser, in order (name, address, script that lists the results). On the laptop the
# DuckDuckGo and Startpage pages answer the hidden Edge, while Bing asks it to solve a challenge.
ENGINES = (
    ("duckduckgo", "https://duckduckgo.com/?q={q}&kl=us-en&kp=1",
     """() => [...document.querySelectorAll('article[data-testid=result]')].map(r => {
       const a = r.querySelector('[data-testid=result-title-a]'); const p = r.querySelector('[data-result=snippet]');
       return a ? {title: a.innerText, url: a.href, snippet: p ? p.innerText : ''} : null}).filter(Boolean)"""),
    ("startpage", "https://www.startpage.com/do/search?q={q}",
     """() => [...document.querySelectorAll('div.result')].map(r => {
       const a = r.querySelector('a.result-title'); const p = r.querySelector('p.description');
       return a ? {title: a.innerText, url: a.href, snippet: p ? p.innerText : ''} : null}).filter(Boolean)"""),
    ("bing", "https://www.bing.com/search?q={q}&setlang=en&cc=US&adlt=strict",
     """() => [...document.querySelectorAll('li.b_algo')].map(li => {
       const a = li.querySelector('h2 a'); const p = li.querySelector('p');
       return a ? {title: a.innerText, url: a.href, snippet: p ? p.innerText : ''} : null}).filter(Boolean)"""),
)


CHECK_PARAMS = {"solution", "js_challenge", "jsc_token", "jsc_orig_r"}  # Reddit's robot-check answer


class BrowserError(NotFound):
    pass


def clean_url(url: str) -> str:
    """The page's address without the robot-check answer Reddit adds, so sources cite the real link."""
    u = urlsplit(url)
    pairs = parse_qsl(u.query, keep_blank_values=True)
    if not (u.hostname or "").endswith("reddit.com") or "js_challenge" not in dict(pairs):
        return url
    return urlunsplit(u._replace(query=urlencode([(k, v) for k, v in pairs if k not in CHECK_PARAMS])))


class _Relay(socketserver.BaseRequestHandler):
    """One browser connection: CONNECT host:port (https) or a plain http request, to an internet address only."""

    def handle(self) -> None:
        client = self.request
        client.settimeout(IDLE_S)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = client.recv(4096)
            if not chunk or len(head) > MAX_HEAD:
                return
            head += chunk
        head, rest = head.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ")
        except ValueError:
            return self._refuse(client, 400)
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            host = host.strip("[]")
        else:
            u = urlsplit(target)
            if u.scheme != "http" or not u.hostname:
                return self._refuse(client, 400)
            host, port = u.hostname, str(u.port or 80)
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            kept = [h for h in lines[1:] if h.split(":", 1)[0].strip().lower()
                    not in ("proxy-connection", "connection", "keep-alive")]
            head = "\r\n".join([f"{method} {path} {version}", *kept, "Connection: close"]).encode("latin-1")
        try:
            addresses = self.server.resolve(host)
        except (ValueError, NotFound) as exc:
            log.info("browser gate refused %s: %s", host, exc)
            return self._refuse(client, 403)
        upstream = None
        for address in addresses:  # the first may be unreachable here (an IPv6 address on an IPv4-only network)
            try:
                upstream = socket.create_connection((address, int(port)), timeout=CONNECT_S)
                upstream.settimeout(IDLE_S)
                break
            except OSError as exc:
                log.info("browser gate couldn't reach %s at %s: %s", host, address, exc)
        if upstream is None:
            return self._refuse(client, 502)
        with upstream:
            if method == "CONNECT":
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                upstream.sendall(head + b"\r\n\r\n")
            if rest:
                upstream.sendall(rest)
            self._pipe(client, upstream)

    @staticmethod
    def _refuse(client, status: int) -> None:
        client.sendall(f"HTTP/1.1 {status} Refused\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())

    @staticmethod
    def _pipe(a, b) -> None:
        with selectors.DefaultSelector() as sel:
            sel.register(a, selectors.EVENT_READ, b)
            sel.register(b, selectors.EVENT_READ, a)
            while True:
                ready = sel.select(IDLE_S)
                if not ready:
                    return
                for key, _ in ready:
                    try:
                        data = key.fileobj.recv(65536)
                        if not data:
                            return
                        key.data.sendall(data)
                    except OSError:
                        return


class Gate(socketserver.ThreadingTCPServer):
    """The browser's proxy on 127.0.0.1: every connection goes to an address `resolve` approved, which also stops a
    name that looks public but points at this computer the moment it is used."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, resolve: Callable[[str], list[str]] = public_addresses):
        super().__init__(("127.0.0.1", 0), _Relay)
        self.resolve = resolve
        threading.Thread(target=self.serve_forever, daemon=True, name="browser-gate").start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def close(self) -> None:
        self.shutdown()
        self.server_close()


class BrowserReader:
    """One hidden browser per page or search, one at a time (Playwright's browser belongs to the thread that
    started it, and the laptop has 2 cores)."""

    def __init__(self, check_address: Callable[[str], str] = _public, launch: Optional[dict] = None,
                 load_timeout_ms: int = LOAD_TIMEOUT_MS, settle_ms: int = SETTLE_MS,
                 resolve: Callable[[str], list[str]] = public_addresses):
        self.check = check_address
        self.resolve = resolve
        # Edge is signed by Microsoft and already installed, so Smart App Control allows it and nothing is downloaded
        self.launch = launch if launch is not None else ({"channel": "msedge"} if sys.platform == "win32" else {})
        self.load_timeout_ms, self.settle_ms = load_timeout_ms, settle_ms
        self.engines = ENGINES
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

    def search(self, query: str, limit: int = 8, keep: Callable[[dict], bool] | None = None) -> list[dict]:
        """Results from the first search page that gives any `keep` accepts, read as a person would see them."""
        problems = []
        for name, address, script in self.engines:
            def results(page, script=script) -> list[dict]:
                found = []
                for r in page.evaluate(script) or []:
                    href = _bing_target(html.unescape(str(r.get("url") or "")))
                    item = {"title": str(r.get("title") or "").strip(), "url": href,
                            "snippet": str(r.get("snippet") or "").strip()}
                    if href.startswith(("http://", "https://")) and (keep is None or keep(item)):
                        found.append(item)
                    if len(found) >= limit:
                        break
                return found
            try:
                found = self._with_page(address.format(q=quote_plus(query)), results)
            except NotFound as exc:
                problems.append(f"{name}: {exc}")
                continue
            if found:
                return found
            problems.append(f"{name}: no matching results (it may want a robot check)")
        log.info("browser search found nothing: %s", "; ".join(problems))
        return []

    # ---- the browser ----------------------------------------------------------------------------------
    def _with_page(self, url: str, use):
        why = self.unavailable()
        if why:
            raise BrowserError(why)
        from playwright.sync_api import Error as PlaywrightError, sync_playwright
        with self._lock:
            gate = Gate(self.resolve)
            try:
                with sync_playwright() as pw:
                    launch = dict(self.launch)
                    # Chromium skips proxies for this computer unless told not to; through the gate it is refused
                    launch["args"] = [*launch.get("args", []), "--proxy-bypass-list=<-loopback>"]
                    browser = pw.chromium.launch(headless=True, proxy={"server": gate.url}, **launch)
                    try:
                        context = browser.new_context(user_agent=BROWSER_UA, locale="en-US",
                                                      viewport={"width": 1280, "height": 900})
                        page = context.new_page()
                        page.set_default_timeout(self.load_timeout_ms)
                        answers = []  # the page's own status codes, kept for when the browser shows its error page
                        page.on("response", lambda r: answers.append(r.status)
                                if r.request.is_navigation_request() and r.frame == page.main_frame else None)
                        try:
                            response = page.goto(url, wait_until="domcontentloaded")
                        except PlaywrightError:
                            if not answers or answers[-1] < 400:
                                raise
                            response = None  # Chromium showed its own error page (ERR_HTTP_RESPONSE_CODE_FAILURE)
                        try:
                            page.wait_for_load_state("networkidle", timeout=self.settle_ms)
                        except PlaywrightError:
                            pass  # pages that keep loading (ads, live updates) are read as they are
                        status = response.status if response is not None else answers[-1]
                        if status in (404, 410):
                            raise NotFound(f"not found: {url}")
                        if status >= 400:
                            raise BrowserError(f"{urlparse(url).hostname} answered {status} in the browser too")
                        return use(page)
                    finally:
                        browser.close()
            except (NotFound, ValueError):
                raise
            except PlaywrightError as exc:
                first = (str(exc).strip().splitlines() or ["the browser stopped"])[0][:200]
                log.info("browser read of %s failed: %s", urlparse(url).hostname, first)
                raise BrowserError(f"the browser couldn't open {urlparse(url).hostname}: {first}") from None
            finally:
                gate.close()

    @staticmethod
    def _text(page, max_chars: int) -> dict:
        text = page.inner_text("body") if page.query_selector("body") else ""
        text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        return {"url": clean_url(page.url), "title": (page.title() or "").strip(), "text": text[:max_chars],
                "more": len(text) > max_chars, "browser": True}
