

def test_the_dashboard_link_goes_on_the_systemctl_status_line(tmp_path, monkeypatch):
    import socket
    from legalprivacy.service import notify_status, systemd_unit
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert notify_status("x") is False                                    # not under systemd: nothing
    path = str(tmp_path / "n.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    srv.bind(path)
    try:
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        assert notify_status("Dashboard: http://127.0.0.1:8765/?t=abc") is True
        assert srv.recv(200) == b"STATUS=Dashboard: http://127.0.0.1:8765/?t=abc"
    finally:
        srv.close()
    assert "NotifyAccess=main" in systemd_unit(["/x"])
