"""The Requests table in the web dashboard: clicking a row shows the whole address."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

HTML = (Path(__file__).parent.parent / "legalprivacy" / "web" / "index.html").read_text(encoding="utf-8")
ONION = "http://" + "abcdefghij" + "k" * 40 + "uvwxyz" + ".onion/page?a=1&b=2"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_an_onion_address_is_in_the_row_both_shortened_and_in_full():
    fns = "\n".join(re.search(rf"^function {n}\(.*$", HTML, re.M).group(0) for n in ("shortUrl", "urlCell"))
    js = ("const esc=s=>String(s).replace(/&/g,'&amp;');" + fns
          + f"\nconsole.log(JSON.stringify([urlCell({json.dumps(ONION)}),urlCell('https://example.com/x')]))")
    onion, plain = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert '<span class="ushort">http://abcdefghij…uvwxyz.onion/page' in onion
    assert f'<span class="ufull">{ONION.replace("&", "&amp;")}</span>' in onion
    assert plain == "https://example.com/x"


def test_opening_a_row_swaps_the_short_address_for_the_full_one():
    assert "#actTable .ufull,#actTable tr.open .ushort{display:none}" in HTML
    assert "#actTable tr.open .ufull{display:inline}" in HTML


def test_an_opened_row_stays_open_when_new_requests_redraw_the_table():
    assert "openHits.has(h.seq)?' class=\"open\"'" in HTML
    assert "hits=[];openHits.clear()" in HTML       # request numbers start over when the app restarts
