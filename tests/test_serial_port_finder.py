from types import SimpleNamespace as NS

import serial_port_finder as spf


def port(dev, desc="", vid=None, pid=None, mfr=""):
    return NS(device=dev, description=desc, vid=vid, pid=pid, manufacturer=mfr, hwid="")


def test_usb_adapters_are_ranked_and_bluetooth_ignored(monkeypatch):
    monkeypatch.setattr(spf, "_comports", lambda: [
        port("COM1", "Communications Port (COM1)"),
        port("COM4", "Standard Serial over Bluetooth link (COM4)"),
        port("COM7", "USB-SERIAL CH340 (COM7)", 0x1A86, 0x7523),
    ])
    assert [c["device"] for c in spf.list_usb_serial_ports()] == ["COM7"]


def test_finds_port_where_vfd_answers(monkeypatch):
    monkeypatch.setattr(spf, "_comports", lambda: [
        port("COM3", "USB Serial Port", 0x0403, 0x6001), port("COM5", "USB-SERIAL CH340", 0x1A86, 0x7523)])
    res = spf.find_vfd_port("COM3", probe=lambda dev, *a: dev == "COM5")
    assert res["port"] == "COM5" and res["verified"]


def test_configured_port_is_tried_first(monkeypatch):
    monkeypatch.setattr(spf, "_comports", lambda: [
        port("COM3", "USB Serial Port", 0x0403, 0x6001), port("COM5", "USB-SERIAL CH340", 0x1A86, 0x7523)])
    tried = []
    spf.find_vfd_port("COM5", probe=lambda dev, *a: tried.append(dev) or True)
    assert tried == ["COM5"]


def test_single_adapter_returned_even_if_drive_is_off(monkeypatch):
    monkeypatch.setattr(spf, "_comports", lambda: [port("COM9", "USB Serial", 0x10C4, 0xEA60)])
    res = spf.find_vfd_port("auto", probe=lambda *a: False)
    assert res["port"] == "COM9" and not res["verified"]


def test_no_adapter(monkeypatch):
    monkeypatch.setattr(spf, "_comports", lambda: [])
    res = spf.find_vfd_port("auto", probe=lambda *a: True)
    assert res["port"] is None


def test_port_exists(monkeypatch):
    monkeypatch.setattr(spf, "_comports", lambda: [port("COM5")])
    assert spf.port_exists("com5") and not spf.port_exists("COM6") and not spf.port_exists("auto")


def test_persist_env_port_keeps_other_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("RTSP_URL=rtsp://x\nVFD_PORT=COM3\nAUTH_PASS=abc\n", encoding="utf-8")
    assert spf.persist_env_port(env, "COM8")
    assert env.read_text() == "RTSP_URL=rtsp://x\nVFD_PORT=COM8\nAUTH_PASS=abc\n"
    assert (tmp_path / ".env.bak").exists()
    assert not spf.persist_env_port(env, "COM8")          # unchanged -> no rewrite
    env.write_text("A=1\n"); spf.persist_env_port(env, "COM2")
    assert env.read_text() == "A=1\nVFD_PORT=COM2\n"
