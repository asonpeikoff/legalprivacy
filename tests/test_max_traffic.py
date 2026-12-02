"""Max traffic: one press for the most noise the settings allow, a second press puts back what was set (offline)."""
import http.client
import json
import threading

from legalprivacy.controller import Controller


def _ctl(tmp_path, monkeypatch):
    monkeypatch.setenv("LEGALPRIVACY_HOME", str(tmp_path))
    return Controller(str(tmp_path / "config.yaml"))


def test_max_traffic_turns_everything_up_and_a_second_press_puts_back_your_own_settings(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    c.apply_config({"rate": {"mode": "random", "level": 4, "randomness": 0.7, "auto_correct": True},
                    "extras": {"activity": "balance"}})
    assert c.state()["max_traffic"]["on"] is False
    m = c.set_max_traffic(True)
    r = c.profile.rate
    assert m["on"] and m["since"] and (r.mode, r.level, r.auto_correct) == ("steady", 10.0, False)
    assert c.profile.extras.activity == "off" and c.profile.rate.randomness == 0.7
    assert "isn't running" in m["note"]
    assert c.set_max_traffic(True)["note"] == "Max traffic is already on."
    m = c.set_max_traffic()                                    # no argument: a toggle, like the button
    r = c.profile.rate
    assert not m["on"] and (r.mode, r.level, r.randomness, r.auto_correct) == ("random", 4.0, 0.7, True)
    assert c.profile.extras.activity == "balance"
    assert any("Max traffic on" in e["message"] for e in c.log.since(0))


def test_max_traffic_survives_a_restart_and_still_knows_what_to_put_back(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    c.apply_config({"rate": {"level": 3}})
    c.set_max_traffic(True)
    c2 = Controller(str(tmp_path / "config.yaml"))
    assert c2.max_traffic_status()["on"] and c2.profile.rate.level == 10.0
    c2.set_max_traffic(False)
    assert c2.profile.rate.level == 3.0 and not c2.max_traffic_status()["on"]


def test_the_safety_rails_stay_and_are_named(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    c.apply_config({"extras": {"daily_data_mb": 500, "active_hours": True}})
    m = c.set_max_traffic(True)
    assert c.profile.extras.daily_data_mb == 500 and c.profile.extras.active_hours
    assert "500 MB" in m["note"] and "active hours" in m["note"]


def test_the_dashboard_button_route(tmp_path, monkeypatch):
    c = _ctl(tmp_path, monkeypatch)
    from legalprivacy.webui import UIServer
    srv = UIServer(c, port=0)
    threading.Thread(target=srv.httpd.serve_forever, daemon=True).start()
    try:
        def post(body):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
            conn.request("POST", "/api/maxtraffic", body=json.dumps(body),
                         headers={"X-Token": srv.token, "Content-Type": "application/json"})
            r = conn.getresponse()
            out = (r.status, json.loads(r.read() or b"{}"))
            conn.close()
            return out
        st, m = post({"on": True})
        assert st == 200 and m["on"] and c.profile.rate.level == 10.0
        st, m = post({"on": False})
        assert st == 200 and not m["on"]
    finally:
        srv.httpd.shutdown()
