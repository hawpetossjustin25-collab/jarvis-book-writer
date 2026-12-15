"""The real browser Jarvis opens pages in when a site turns plain requests away (Playwright; Edge on Windows)."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import pytest

from jarvis_books.computer.browser_read import BrowserError, BrowserReader
from jarvis_books.errors import NotFound

PAGE = b"""<html><head><title>r/gamedev</title></head><body><div id="post">loading</div>
<script>
fetch('http://localhost:' + location.port + '/private-data').catch(() => {});
document.getElementById('post').innerText = 'Selling my first game on Steam: ' + 'wishlists matter. '.repeat(3);
</script></body></html>"""
RESULTS = b"""<html><body><ol><li class="b_algo"><h2><a href="https://store.steampowered.com/">Steam</a></h2>
<p>Sell your game</p></li><li class="b_algo"><h2><a href="file:///etc/passwd">bad</a></h2></li></ol></body></html>"""

WITH_HOP = (b'<html><body><p>' + b"A page with a picture. " * 12 + b'</p><img src="/hop">'
            b'<script>fetch("/hop").catch(() => {});</script></body></html>')


@pytest.fixture
def site():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            path = self.path.split("?")[0]
            if path == "/moved":
                self.send_response(301)
                self.send_header("Location", "/post")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path in ("/hop", "/hop-page"):
                self.send_response(302)  # an internet page sending the browser to this computer
                self.send_header("Location", f"http://localhost:{self.server.server_address[1]}/private-data")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body, status = {"/post": (PAGE, 200), "/search": (RESULTS, 200), "/limited": (b"Too many requests", 429),
                            "/with-hop": (WITH_HOP, 200)}.get(path, (b"", 404))
            self.send_response(status)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", seen
    server.shutdown()


def only_the_test_site(url):
    """Stands in for the internet check (which judges hosts): 127.0.0.1 counts as the internet here, localhost and
    private.example don't."""
    if urlparse(url).hostname in ("localhost", "private.example"):
        raise ValueError("on this computer, not the internet")
    return url


def reader():
    r = BrowserReader(check_address=only_the_test_site, settle_ms=2000)
    if r.unavailable():
        pytest.skip(r.unavailable())
    return r


def run_or_skip(call):
    try:
        return call()
    except BrowserError as exc:
        if "Executable doesn't exist" in str(exc) or "is not found" in str(exc) or "install" in str(exc).lower():
            pytest.skip(f"no browser for Playwright here: {exc}")
        raise


def test_the_browser_reads_text_the_page_makes_with_javascript(site):
    base, seen = site
    out = run_or_skip(lambda: reader().read(base + "/post"))
    assert out["title"] == "r/gamedev" and out["browser"]
    assert out["text"].startswith("Selling my first game on Steam: wishlists matter.")
    assert "/private-data" not in seen  # the page's own requests are checked too


def test_the_browser_search_reads_the_results_page(site):
    base, _ = site
    r = reader()
    r.search_url = base + "/search?q={q}"
    found = run_or_skip(lambda: r.search("sell a game on steam"))
    assert found == [{"title": "Steam", "url": "https://store.steampowered.com/", "snippet": "Sell your game"}]


def test_a_missing_page_is_not_found(site):
    base, _ = site
    with pytest.raises(NotFound, match="not found"):
        run_or_skip(lambda: reader().read(base + "/gone"))


def test_addresses_off_the_internet_are_refused_before_a_browser_starts():
    r = BrowserReader(check_address=only_the_test_site)
    with pytest.raises(ValueError):
        r.read("http://localhost/private")
    hosts = {}
    assert r._allowed("data:image/png;base64,AA", hosts) and not r._allowed("file:///c:/x", hosts)
    assert not r._allowed("http://private.example/x", hosts) and hosts == {"private.example": False}


def test_without_playwright_it_says_so(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_playwright(name, *a, **kw):
        if name.startswith("playwright"):
            raise ImportError(name)
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", no_playwright)
    with pytest.raises(BrowserError, match="Playwright package is missing"):
        BrowserReader(check_address=lambda u: u).read("https://example.org")


def test_redirects_to_this_computer_are_stopped_too(site):
    base, seen = site
    out = run_or_skip(lambda: reader().read(base + "/with-hop"))
    assert out["text"].startswith("A page with a picture.")
    with pytest.raises(NotFound):
        reader().read(base + "/hop-page")
    assert seen.count("/hop") == 2 and "/hop-page" in seen and "/private-data" not in seen


def test_redirects_on_the_internet_are_followed(site):
    base, seen = site
    out = run_or_skip(lambda: reader().read(base + "/moved"))
    assert out["url"] == base + "/post" and out["text"].startswith("Selling my first game on Steam")


def test_an_error_page_in_the_browser_is_not_a_read(site):
    base, _ = site
    with pytest.raises(BrowserError, match="answered 429 in the browser too"):
        run_or_skip(lambda: reader().read(base + "/limited"))
