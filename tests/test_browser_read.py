"""The real browser Jarvis opens pages in when a site turns plain requests away (Playwright; Edge on Windows)."""
from __future__ import annotations

import sys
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

JS_NAV = (b'<html><body>checking your browser'
          b'<script>setTimeout(() => location.href = "/moved", 300)</script></body></html>')


@pytest.fixture
def site():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/favicon.ico":  # Edge asks for one on its own
                seen.append(self.path)
            path = self.path.split("?")[0]
            if self.path == "/kept;v=2?x=1":
                body = b"<html><body>" + b"path parameters arrived. " * 10 + b"</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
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
                            "/with-hop": (WITH_HOP, 200), "/js-nav": (JS_NAV, 200)}.get(path, (b"", 404))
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


def only_the_test_host(host):
    """Stands in for the gate's internet check: 127.0.0.1 counts as the internet here. Its first address is one
    nothing answers on, like an IPv6 address on a network without IPv6."""
    if host != "127.0.0.1":
        raise ValueError(f"{host} is on this computer, not the internet")
    return ["127.0.0.2" if sys.platform != "win32" else "0.0.0.1", "127.0.0.1"]


def reader():
    r = BrowserReader(check_address=only_the_test_site, settle_ms=2000, resolve=only_the_test_host)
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


def test_the_browser_search_uses_the_first_page_with_results(site):
    from jarvis_books.computer.browser_read import ENGINES
    base, seen = site
    r = reader()
    bing = ENGINES[-1][2]
    r.engines = [("challenge", base + "/post?q={q}", ENGINES[0][2]), ("gone", base + "/gone?q={q}", bing),
                 ("bing", base + "/search?q={q}", bing)]
    found = run_or_skip(lambda: r.search("sell a game on steam"))
    assert found == [{"title": "Steam", "url": "https://store.steampowered.com/", "snippet": "Sell your game"}]
    assert [p.split("?")[0] for p in seen if not p.startswith("/private")] == ["/post", "/gone", "/search"]


def test_a_missing_page_is_not_found(site):
    base, _ = site
    with pytest.raises(NotFound, match="not found"):
        run_or_skip(lambda: reader().read(base + "/gone"))


def test_addresses_off_the_internet_are_refused_before_a_browser_starts():
    with pytest.raises(ValueError):
        BrowserReader(check_address=only_the_test_site).read("http://localhost/private")


def test_the_gate_connects_only_to_addresses_it_approves(site):
    import socket
    from jarvis_books.computer.browser_read import Gate
    base, seen = site
    port = base.rsplit(":", 1)[1]
    gate = Gate(only_the_test_host)
    try:
        for target, status in ((f"127.0.0.1:{port}", b"200"), (f"localhost:{port}", b"403")):
            with socket.create_connection(("127.0.0.1", gate.server_address[1]), timeout=5) as s:
                s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
                assert s.recv(100).split(b" ")[1] == status
        with socket.create_connection(("127.0.0.1", gate.server_address[1]), timeout=5) as s:
            s.sendall(f"GET http://127.0.0.1:{port}/post HTTP/1.1\r\nHost: x\r\nProxy-Connection: keep-alive\r\n\r\n"
                      .encode())
            reply = b""
            while chunk := s.recv(65536):
                reply += chunk
        assert reply.startswith(b"HTTP/1.0 200") and b"r/gamedev" in reply and seen[-1] == "/post"
    finally:
        gate.close()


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


def test_a_page_that_moves_itself_with_javascript_is_read_where_it_lands(site):
    base, seen = site
    r = reader()
    out = run_or_skip(lambda: r._with_page(base + "/js-nav", lambda page: (
        page.wait_for_url("**/post", timeout=10000), r._text(page, 15000))[1]))
    assert out["url"] == base + "/post" and out["text"].startswith("Selling my first game on Steam")
    assert seen[:3] == ["/js-nav", "/moved", "/post"]


def test_path_parameters_reach_the_site(site):
    base, seen = site
    out = run_or_skip(lambda: reader().read(base + "/kept;v=2?x=1"))
    assert out["text"].startswith("path parameters arrived.") and "/kept;v=2?x=1" in seen


def test_reddits_robot_check_answer_is_left_out_of_the_address():
    from jarvis_books.computer.browser_read import clean_url
    url = ("https://www.reddit.com/r/gamedev/top/?solution=ab12&js_challenge=1&jsc_token=2824&jsc_orig_r=&t=week")
    assert clean_url(url) == "https://www.reddit.com/r/gamedev/top/?t=week"
    assert clean_url("https://x.org/a;b?q=1&r=") == "https://x.org/a;b?q=1&r="
    assert clean_url("https://x.org/puzzle?solution=4") == "https://x.org/puzzle?solution=4"
    assert clean_url("https://www.reddit.com/r/a/?solution=4") == "https://www.reddit.com/r/a/?solution=4"


def test_off_topic_results_give_way_to_the_next_search_page(site):
    from jarvis_books.computer.browser_read import ENGINES
    base, seen = site
    r = reader()
    bing = ENGINES[-1][2]
    r.engines = [("off topic", base + "/search?q={q}", bing), ("bing", base + "/search?q={q}&again=1", bing)]
    asked = []

    def keep(item):
        asked.append(item["url"])
        return len(asked) > 1
    found = run_or_skip(lambda: r.search("sell a game on steam", keep=keep))
    assert found == [{"title": "Steam", "url": "https://store.steampowered.com/", "snippet": "Sell your game"}]
    assert [p for p in seen if p.startswith("/search")] == ["/search?q=sell+a+game+on+steam",
                                                            "/search?q=sell+a+game+on+steam&again=1"]
