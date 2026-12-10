import json

from legalprivacy.graphhistory import History


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_counts_land_in_the_right_series_and_offline_is_skipped(tmp_path):
    c = Clock()
    h = History(tmp_path / "h.json", 7, c)
    h.note("regular", True)
    h.note("tor", True)
    h.note("tor", False, "timeout")
    h.note("regular", False, "site offline")
    s = h.series(0.5)
    tot = [sum(b[i] for b in s["series"]) for i in range(3)]
    assert tot == [1, 1, 1] and s["bucket_min"] == 1


def test_old_minutes_age_out_and_ranges_pick_bucket_sizes(tmp_path):
    c = Clock()
    h = History(tmp_path / "h.json", 1, c)
    h.note("regular", True)
    c.t += 2 * 86400
    h.flush()
    assert sum(sum(b) for b in h.series(24)["series"]) == 0
    assert [h.series(x)["bucket_min"] for x in (0.5, 6, 24, 168)] == [1, 5, 15, 60]


def test_saved_file_survives_restart_and_clear_wipes_it(tmp_path):
    c = Clock()
    p = tmp_path / "h.json"
    h = History(p, 7, c)
    h.note("regular", True)
    h.flush()
    assert json.loads(p.read_text())["v"] == 1
    assert sum(sum(b) for b in History(p, 7, c).series(1)["series"]) == 1
    h.clear()
    assert not p.exists() and sum(sum(b) for b in h.series(1)["series"]) == 0


def test_keep_days_zero_writes_nothing_and_deletes_the_file(tmp_path):
    c = Clock()
    p = tmp_path / "h.json"
    h = History(p, 7, c)
    h.note("tor", True)
    h.flush()
    assert p.exists()
    h.set_keep_days(0)
    h.note("tor", True)
    h.flush()
    assert not p.exists()
    assert sum(sum(b) for b in h.series(1)["series"]) == 2
