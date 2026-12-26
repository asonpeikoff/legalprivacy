"""Self-test: AUC maths, separability on known cases, simulation from settings."""
import os
import random
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from legalprivacy.config import Profile, apply_overrides  # noqa: E402
from legalprivacy.domains import DomainPool  # noqa: E402
from legalprivacy.selftest import auc, evaluate, simulate_noise  # noqa: E402

SITES = ["news.example.com", "mail.example.org", "shop.example.net", "forum.example.io", "video.example.com"]


def _person(rng, days=14, start=1_800_000_000.0):
    """Evening browser who keeps returning to a handful of sites."""
    ev = []
    for d in range(days):
        day = start + d * 86400 - (start % 86400)
        for _ in range(rng.randint(15, 30)):
            t = day + rng.uniform(18, 23) * 3600
            ev.append((t, rng.choice(SITES)))
    return sorted(ev)


def test_auc_basics():
    assert auc([(1, 0), (2, 0), (3, 1), (4, 1)]) == 1.0
    assert auc([(1, 1), (2, 1), (3, 0), (4, 0)]) == 0.0
    assert auc([(1, 0), (1, 1)]) == 0.5


def test_noise_that_looks_like_you_scores_near_fifty():
    rng = random.Random(1)
    res = evaluate(_person(rng), _person(random.Random(2)), {})
    assert res["score"] < 62 and res["verdict"] in ("hard to tell apart", "somewhat easy to tell apart")


def test_obvious_noise_is_caught_and_the_giveaway_named():
    rng = random.Random(3)
    real = _person(rng)
    noise = [(1_800_000_000.0 + rng.uniform(0, 14 * 86400) - (1_800_000_000.0 % 86400) + 0, f"site{rng.randint(0, 5000)}.example.com")
             for _ in range(400)]
    noise = [(t - (t % 86400) + rng.uniform(2, 8) * 3600, s) for t, s in noise]          # 2am–8am, random sites
    res = evaluate(real, sorted(noise), {})
    assert res["score"] >= 90 and res["verdict"].startswith("very easy")
    assert {t["feature"] for t in res["tells"]} & {"hour", "revisit"}


def test_too_little_data_is_reported_not_guessed():
    assert "error" in evaluate([(0.0, "a.com")] * 10, [(0.0, "b.com")] * 10, {})


def test_simulation_respects_active_hours_and_window():
    p = Profile(name="t")
    apply_overrides(p, {"extras": {"active_hours": True, "active_from": 9, "active_to": 17}})
    since = time.mktime((2026, 11, 2, 0, 0, 0, 0, 0, -1))
    ev = simulate_noise(p, DomainPool(random.Random(1), None), since, since + 3 * 86400)
    assert len(ev) > 50 and all(since <= t < since + 3 * 86400 for t, _ in ev)
    assert all(9 <= time.localtime(t).tm_hour < 17 for t, _ in ev)


def test_ml_report_has_the_numbers_a_data_scientist_expects_and_predicts(zone):
    zone("UTC")                                                           # the made-up visits below use UTC hours
    from legalprivacy.selftest import predict
    rng = random.Random(3)
    real = _person(rng)
    noise = sorted((t - (t % 86400) + rng.uniform(2, 8) * 3600, f"site{rng.randint(0, 5000)}.example.com")
                   for t, _ in _person(random.Random(4)))
    res = evaluate(real, noise, {})
    for k in ("auc", "ci95", "folds", "roc", "confusion", "accuracy", "precision", "recall", "f1",
              "log_loss", "giveaways", "hours", "warnings", "_model"):
        assert k in res, k
    assert len(res["folds"]) == 5 and res["ci95"][0] <= res["auc"] <= res["ci95"][1] + 0.5
    c = res["confusion"]
    assert c["tp"] + c["fp"] + c["tn"] + c["fn"] == 2 * res["compared"]
    assert res["roc"][0] == [0.0, 0.0] and res["roc"][-1] == [1.0, 1.0]
    assert sum(res["hours"]["you"]) == sum(res["hours"]["noise"]) == res["compared"]
    model = res["_model"]
    assert predict(model, "site42.example.com", 4, 2, {}) > 50 > predict(model, SITES[0], 21, 2, {})


def test_stronger_observer_reports_future_events_and_low_false_alarm_rates():
    from legalprivacy.selftest import accuracy_at_fpr, featurize, precision_at_prevalence, rates_at_fpr
    rng = random.Random(3)
    real = _person(rng)
    noise = sorted((t - (t % 86400) + random.Random(4).uniform(2, 8) * 3600, f"site{i}.example.com")
                   for i, (t, _) in enumerate(_person(random.Random(4))))
    g = evaluate(real, noise, {})["strong"]
    assert g["auc"] >= 90 and g["forward_auc"] >= 90 and g["tpr_at_1pct_fpr"] >= 90
    like_you = evaluate(_person(random.Random(1)), _person(random.Random(2)), {})["strong"]
    assert like_you["auc"] < 65 and like_you["tpr_at_1pct_fpr"] < 25
    assert "note" in g                                                  # few of your visits: the rare-error rate is rough
    assert "1-in-100,000" in g["note"] and "1 false alarm in " in g["note"]   # the note says what it really allows
    for key in ("tpr_at_1_in_100000_fpr", "accuracy_at_1_in_100000_fpr"):
        assert 0 <= g[key] <= 100, f"{key} is a percentage a person can read: {g[key]}"
    # base rate: a 1% false-alarm rate still buries rare noise in accusations
    assert precision_at_prevalence(1.0, 0.01, 0.01) < 0.51 and precision_at_prevalence(1.0, 0.0, 0.01) == 1.0
    sc = [(float(i), 0) for i in range(1000)] + [(float(i) + 0.5, 1) for i in range(0, 1000, 2)]
    assert 0 <= rates_at_fpr(sc)[0.01] <= 1
    # accuracy at 1 in 100,000, counted by hand: the bar is the highest "you" score (999), so 10 of 20
    # noise events clear it and all 1,000 of your visits sit at or below it: (10 + 1000) / 1020
    tiny = [(float(i), 0) for i in range(1000)] + [(1000.0, 1)] * 10 + [(0.0, 1)] * 10
    assert rates_at_fpr(tiny, fprs=(0.00001,))[0.00001] == 0.5
    assert abs(accuracy_at_fpr(tiny)[0.00001] - 1010 / 1020) < 1e-9
    # bursts: three requests within a minute are a burst, an isolated one is not
    rows = featurize([(0.0, "a.com", 0), (5.0, "b.com", 0), (9.0, "c.com", 0), (4000.0, "d.com", 0)], {})
    assert rows[0][0]["burst"] == "0" and rows[2][0]["burst"] == "2-3" and rows[3][0]["burst"] == "0"
    assert rows[1][0]["stay"] == "0"


@pytest.fixture
def zone(monkeypatch):
    """Run a test in another time zone (Unix only)."""
    if not hasattr(time, "tzset"):
        pytest.skip("this system can't change its time zone for one test")

    def set_zone(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()
    yield set_zone
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("tz", ["UTC", "America/Chicago", "Asia/Kolkata", "Asia/Tokyo"])
def test_demo_person_lives_in_your_time_zone(zone, tz):
    from legalprivacy.selftest import demo_person
    zone(tz)
    since = 1_772_000_000.0                                               # includes a US clock change (8 March 2026)
    ev = demo_person(since, since + 14 * 86400)
    hours = [time.localtime(t).tm_hour for t, _ in ev]
    assert len(ev) > 300 and not [h for h in hours if 2 <= h < 7]         # asleep at 3 am, wherever you are
    assert sum(19 <= h <= 23 for h in hours) / len(hours) > 0.3           # and online in the evening


def test_demo_person_looks_like_a_person_and_the_demo_stays_out_of_your_history(tmp_path, monkeypatch):
    from legalprivacy.controller import Controller
    from legalprivacy.selftest import DEMO_HABITS, demo_person
    since = 1_800_000_000.0
    ev = demo_person(since, since + 14 * 86400)
    assert len(ev) > 400 and ev == sorted(ev) and all(since <= t < since + 14 * 86400 for t, _ in ev)
    top = {h for h, _ in DEMO_HABITS}
    assert sum(1 for _, s in ev if s in top) / len(ev) > 0.6              # a few favourite sites dominate
    assert any(a[1] == b[1] for a, b in zip(ev, ev[1:], strict=False))    # and visits come in runs on one site
    hours = [time.localtime(t).tm_hour for t, _ in ev]
    assert sum(1 for h in hours if 2 <= h < 7) == 0                       # nobody browses at 3 am
    monkeypatch.setenv("HOME", str(tmp_path))
    c = Controller(str(tmp_path / "p.yaml"))
    r = c.selftest(14, demo=True)
    assert r["baseline"]["source"] == "demo" and r["compared"] >= 50 and "error" not in r and "strong" in r
    assert not c.app.get("ml_history")                                    # a demo score is not a score about you
