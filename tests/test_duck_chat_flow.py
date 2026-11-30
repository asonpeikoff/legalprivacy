"""The duck.ai chat: its welcome / terms screen comes BEFORE the chat box, so the box must be looked for after it."""
import random

from legalprivacy.browser import BrowserTransport
from legalprivacy.transports import Target


class _Btn:
    def __init__(self, page):
        self.page = page
        self.first = self

    def count(self):
        return 1 if self.page.terms else 0

    def is_visible(self):
        return self.page.terms

    def click(self):
        self.page.terms = False
        self.page.clicked += 1


class _Box:
    def __init__(self, page):
        self.page = page
        self.first = self

    def count(self):
        return 0 if self.page.terms else 1

    def is_visible(self):
        return not self.page.terms

    def is_enabled(self):
        return True

    def click(self):
        pass

    def evaluate(self, js):
        return True

    def input_value(self):
        return ""

    def wait_for(self, **kw):
        if self.page.terms:
            raise TimeoutError("not visible")


class _None:
    first = None

    def count(self):
        return 0


class _Keys:
    def __init__(self, page):
        self.page = page

    def type(self, ch, delay=0):
        self.page.typed += ch

    def press(self, k):
        self.page.sent.append(self.page.typed)
        self.page.typed = ""


class _Page:
    url = "https://duck.ai/"

    def __init__(self, terms=True):
        self.terms, self.clicked, self.typed, self.sent = terms, 0, "", []
        self.keyboard = _Keys(self)
        self.n = 0

    def goto(self, *a, **k):
        return None

    def locator(self, sel):
        return _Box(self) if "textarea" in sel else _None()

    def get_by_role(self, role, name=None):
        return _Btn(self) if role == "button" else _None()

    def wait_for_timeout(self, ms):
        pass

    def evaluate(self, js):
        self.n += 1
        return 100                       # the reply has finished: the page stops changing

    def title(self):
        return "Duck.ai"


class _Driver:
    rng = random.Random(1)

    def pause(self, s):
        pass

    def browse(self, dwell=0):
        return {}


def _transport():
    b = BrowserTransport.__new__(BrowserTransport)
    b.rng = random.Random(3)
    b.stop_event = None
    b.scale = lambda: 0.0
    b._doing = lambda *a, **k: None
    return b


def test_terms_screen_first_then_the_chat_is_sent():
    page = _Page(terms=True)
    t = Target(url="https://duck.ai/", role="chat", script=["hello there", "and another"], accept_terms=True)
    res = _transport()._chat_hit(page, _Driver(), t, {})
    assert res.error is None and res.status == 200, res.error
    assert page.clicked == 1 and page.sent == ["hello there", "and another"]
    assert res.detail.startswith("chat: 2 messages")


def test_terms_screen_without_the_users_ok_starts_no_chat():
    page = _Page(terms=True)
    t = Target(url="https://duck.ai/", role="chat", script=["hi"], accept_terms=False)
    res = _transport()._chat_hit(page, _Driver(), t, {})
    assert page.clicked == 0 and not page.sent and "needs your OK" in res.detail
