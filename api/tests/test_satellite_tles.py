"""TLE refresh: fallback source, backoff and never blocking once data is held."""
import json
import urllib.error
from threading import Event

import pytest

from app.services import satellites as sats

IDS = [sat["norad_id"] for sat in sats.HAM_SATELLITES]
NOW = 1_798_815_600.0  # 2027-01-01 15:00 UTC


def _line1(norad_id, epoch="27001.50000000"):
    return f"1 {norad_id:05d}U 98067A   {epoch}  .00007205  00000-0  13367-3 0  9992"


def _celestrak(norad_id):
    return f"CT-{norad_id}\r\n{_line1(norad_id)}\r\n2 {norad_id:05d}\r\n"


def _satnogs(ids):
    return json.dumps([
        {"norad_cat_id": i, "tle0": f"0 SN-{i}", "tle1": _line1(i), "tle2": f"2 {i:05d}"}
        for i in ids
    ])


@pytest.fixture
def net(monkeypatch):
    """Record requests and answer them with `net.reply(url)`."""
    class Net:
        calls = []
        now = NOW

        def get(self, url, timeout):
            self.calls.append(url)
            return self.reply(url)

    fake = Net()
    fake.calls = []
    monkeypatch.setattr(sats, "_http_get", fake.get)
    monkeypatch.setattr(sats, "_tles", {})
    monkeypatch.setattr(sats, "_tle_next_refresh", 0.0)
    monkeypatch.setattr(sats._time, "time", lambda: fake.now)
    return fake


def _names(rows):
    return [row["tle_name"] for row in rows]


def _unreachable(url):
    if "celestrak" in url:
        raise TimeoutError
    return _satnogs(IDS[1:] + [99999])


def test_celestrak_alone_is_enough(net):
    net.reply = lambda url: _celestrak(int(url.split("CATNR=")[1].split("&")[0]))
    assert _names(sats.fetch_satellite_tles()) == [f"CT-{i}" for i in IDS]
    assert len(net.calls) == len(IDS)
    sats.fetch_satellite_tles()
    assert len(net.calls) == len(IDS)


def test_unreachable_celestrak_is_tried_once_then_satnogs(net):
    net.reply = _unreachable
    rows = sats.fetch_satellite_tles()
    assert _names(rows) == [f"SN-{i}" for i in IDS[1:]]
    assert rows[0]["tle_line1"].startswith("1 ") and rows[0]["frequencies"]
    assert len(net.calls) == 2


def test_missing_satellite_does_not_stop_the_others(net):
    def reply(url):
        if "satnogs" in url:
            return "[]"
        norad_id = int(url.split("CATNR=")[1].split("&")[0])
        if norad_id == IDS[0]:
            raise urllib.error.HTTPError(url, 404, "gone", {}, None)
        return "No GP data found" if norad_id == IDS[1] else _celestrak(norad_id)

    net.reply = reply
    assert _names(sats.fetch_satellite_tles()) == [f"CT-{i}" for i in IDS[2:]]


def test_total_failure_backs_off(net):
    def reply(url):
        raise TimeoutError

    net.reply = reply
    assert sats.fetch_satellite_tles() == []
    assert sats.fetch_satellite_tles() == []
    assert len(net.calls) == 2
    net.now += sats._TLE_RETRY
    net.reply = _unreachable
    assert len(sats.fetch_satellite_tles()) == len(IDS) - 1


def test_held_elements_are_returned_while_refreshing_until_too_old(net):
    net.reply = _unreachable
    first = sats.fetch_satellite_tles()
    started, release = Event(), Event()

    def slow(url):
        started.set()
        assert release.wait(5)
        raise TimeoutError

    net.reply = slow
    net.now += sats._TLE_REFRESH
    try:
        assert sats.fetch_satellite_tles() == first
        assert started.wait(5)
        assert sats.fetch_satellite_tles() == first
    finally:
        release.set()
    with sats._tle_lock:  # wait for the background refresh
        pass
    assert sats.fetch_satellite_tles() == first
    net.now += sats._TLE_MAX_AGE
    sats._tle_next_refresh = net.now + 1
    assert sats.fetch_satellite_tles() == []


def test_elements_are_aged_by_their_own_date():
    assert sats._tle_epoch(_line1(25544)) == NOW - 3 * 3600
    assert sats._tle_epoch(_line1(25544, "99365.00000000")) == 946598400.0
    assert sats._tle_epoch("1 garbage") == 0.0
