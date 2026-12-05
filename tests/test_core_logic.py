"""core_logic.py against tests/core_vectors.json (the same file tools/core_logic.R is checked against)."""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_saved_answers_still_match_the_rules(tmp_path):
    saved = (ROOT / "tests" / "core_vectors.json").read_text(encoding="utf-8")
    subprocess.run([sys.executable, str(ROOT / "tools" / "make_core_vectors.py")], check=True, cwd=ROOT,
                   env={"PYTHONPATH": str(ROOT), "PATH": ""})
    assert json.loads((ROOT / "tests" / "core_vectors.json").read_text(encoding="utf-8")) == json.loads(saved)


def test_ladder_times_always_come_in_order():
    from legalprivacy import core_logic as c
    import random
    rng = random.Random(1)
    for _ in range(200):
        t = c.draw_ladder_times([rng.random() for _ in range(c.LAD_DRAWS)])
        assert t["probe"] + c.MIN_GAP <= t["newid"] and t["newid"] + c.MIN_GAP <= t["restart"]
        assert t["restart"] + c.MIN_GAP <= t["reset"] and t["reset"] + c.MIN_GAP <= t["alarm"]
