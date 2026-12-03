"""A chat on duck.ai: the terms screen is clicked through, messages are typed like a person, the reply is waited for.
Run against a local page shaped like duck.ai (terms button, textarea, a reply that streams in), because the live site
cannot be loaded from a test run. The guard that blocks a tab move the noise did not announce once broke every chat
at the page load, before duck.ai was even reached — this test would have caught that."""
import os
import random
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from legalprivacy.browser import BrowserTransport, browser_support  # noqa: E402
from legalprivacy.identity import Identity  # noqa: E402
from legalprivacy.transports import Target  # noqa: E402

PAGE = b"""<!doctype html><html><body>
<div id="terms"><h1>Say hello to Duck.ai</h1><p>By clicking "Agree and Continue," you accept the terms.</p>
<button>Agree and Continue</button></div>
<div id="chat" style="display:none">
  <div id="log"></div>
  <textarea placeholder="Ask anything privately"></textarea>
  <button type="submit" aria-label="Send">Send</button>
</div>
<script>
document.querySelector('#terms button').addEventListener('click', () => {
  document.getElementById('terms').style.display = 'none';
  document.getElementById('chat').style.display = 'block';
});
const box = document.querySelector('textarea');
const send = () => {
  const msg = box.value; if (!msg.trim()) return; box.value = '';
  const u = document.createElement('div'); u.textContent = msg; document.getElementById('log').appendChild(u);
  const r = document.createElement('div'); document.getElementById('log').appendChild(r);
  const reply = "Paris is the capital of France. It is known for the Eiffel Tower and its museums.";
  let i = 0;
  const t = setInterval(() => { r.textContent = reply.slice(0, i += 3); if (i >= reply.length) clearInterval(t); }, 60);
};
box.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });
document.querySelector('button[type=submit]').addEventListener('click', send);
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(PAGE)


def _server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


IDENT = Identity(id=1, persona="own", user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36", accept_language="en-US,en;q=0.9",
                 pace="normal", query_taste=[], chromium=True, mobile=False, platform="Windows")


def test_a_chat_gets_past_the_terms_screen_and_two_messages_are_answered():
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    try:
        r = tr.hit(IDENT, Target(url=base + "/", role="chat", timeout=60.0, accept_terms=True, images=False,
                                 script=["What is the capital of France?", "What is a good book about Paris?"]))
        assert r.ok, r.error
        assert r.detail == "chat: 2 messages", r.detail
    finally:
        tr.close()
        srv.shutdown()


def test_a_chat_that_may_not_accept_the_terms_stops_at_the_terms_screen():
    ok, _ = browser_support()
    if not ok:
        print("    (skipped: no browser)")
        return
    srv, base = _server()
    tr = BrowserTransport(scale=lambda: 0.08, rng=random.Random(7))
    try:
        r = tr.hit(IDENT, Target(url=base + "/", role="chat", timeout=60.0, accept_terms=False, images=False,
                                 script=["What is the capital of France?"]))
        assert r.ok, r.error
        assert r.detail == "chat not started: its terms screen needs your OK", r.detail
    finally:
        tr.close()
        srv.shutdown()


def test_duck_chat_is_on_by_default_again():
    from legalprivacy.config import ExtrasConfig
    assert ExtrasConfig().duck_chat is True
    from legalprivacy.controller import move_old_defaults_v8, move_old_defaults_v9
    from legalprivacy.config import Profile
    p = Profile(name="test")
    p.extras.duck_chat = False
    assert move_old_defaults_v8(p) == [] and p.extras.duck_chat is False
    assert move_old_defaults_v9(p) == ["chat noise on duck.ai: on again (the chat method works now)"]
    assert p.extras.duck_chat is True
