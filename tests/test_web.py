"""Login, sessions and the private pages."""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.memory.store import Store
from app.models import Reference
from app.web import auth
from app.web.pages import brief_body
from tests.conftest import PASSWORD

BRIEF = """🌅 BRIEF — 2026-12-30

Dollar slipped <b>while</b> crude rose.

---

• Strike on Havana — Reactions are arriving (+5 more sources)
• Waiting game begins

NUMBERS
• WTI crude oil: 86.64 $ per barrel, +2.17 vs prior day

Sources: https://briefing.poroq.com/refs/2026-12-30"""

PRIVATE = ["/brief", "/brief/2026-12-30", "/refs", "/refs/2026-12-30"]


@pytest.fixture
def client():
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


@pytest.fixture
def signed_in(client):
    client.cookies.set(auth.COOKIE, auth.make_session())
    return client


def _save(*days: str) -> None:
    store = Store()
    for day in days:
        store.save_brief(day, BRIEF, [Reference(section="Stories", label="A story", url="https://example.com/a")])
    store.close()


def _login(client, password: str, next_path: str = "/brief", address: str | None = None):
    headers = {"X-Real-IP": address} if address else {}
    return client.post("/login", data={"password": password, "next": next_path}, headers=headers)


# ---- public pages

def test_landing_is_public_and_links_to_the_case_study(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert 'href="/case-study/"' in resp.text and 'href="/login"' in resp.text


def test_no_api_docs_are_served(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# ---- the gate

@pytest.mark.parametrize("path", PRIVATE)
def test_private_pages_redirect_to_login_without_a_session(client, path):
    _save("2026-12-30")
    resp = client.get(path)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/login?next={path}"
    assert "Havana" not in resp.text


@pytest.mark.parametrize("path", PRIVATE)
def test_private_pages_are_closed_when_login_is_not_set_up(client, monkeypatch, path):
    _save("2026-12-30")
    client.cookies.set(auth.COOKIE, auth.make_session())
    monkeypatch.setattr("app.config.settings.dash_password_hash", "")
    assert client.get(path).status_code == 503
    assert client.get("/login").status_code == 503
    assert _login(client, "").status_code == 503


@pytest.mark.parametrize("path", PRIVATE)
def test_private_pages_open_with_a_session_and_are_never_cached(signed_in, path):
    _save("2026-12-30")
    resp = signed_in.get(path)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "private, no-store"


# ---- signing in

def test_right_password_sets_a_locked_down_cookie_and_goes_to_next(client):
    resp = _login(client, PASSWORD, "/refs/2026-12-30")
    assert resp.status_code == 303 and resp.headers["location"] == "/refs/2026-12-30"
    cookie = resp.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert f"max-age={auth.SESSION_SECONDS}" in cookie
    _save("2026-12-30")
    assert client.get("/brief").status_code == 200  # the cookie it was given works


def test_wrong_password_is_refused_and_sets_no_cookie(client):
    resp = _login(client, "not the password")
    assert resp.status_code == 401 and "set-cookie" not in resp.headers
    assert "not right" in resp.text


def test_five_failures_lock_one_address_and_leave_others_alone(client):
    for _ in range(auth.ADDRESS_LIMIT):
        assert _login(client, "wrong", address="203.0.113.7").status_code == 401
    assert _login(client, PASSWORD, address="203.0.113.7").status_code == 429  # even the right one
    assert _login(client, PASSWORD, address="203.0.113.8").status_code == 303


def test_ipv6_addresses_in_one_64_share_a_lockout(client):
    for i in range(auth.ADDRESS_LIMIT):
        _login(client, "wrong", address=f"2001:db8:1:2::{i + 1}")
    assert _login(client, PASSWORD, address="2001:db8:1:2:ffff::9").status_code == 429
    assert _login(client, PASSWORD, address="2001:db8:1:3::1").status_code == 303


def test_global_cap_stops_guessing_from_many_addresses(client):
    for i in range(auth.GLOBAL_LIMIT):
        _login(client, "wrong", address=f"198.51.100.{i}")
    assert _login(client, PASSWORD, address="192.0.2.1").status_code == 429


def test_lockout_ends_when_the_window_passes():
    lock = auth.Lockout()
    for _ in range(auth.ADDRESS_LIMIT):
        lock.record_failure("203.0.113.7", now=1000)
    assert lock.locked("203.0.113.7", now=1000 + auth.ADDRESS_WINDOW - 1)
    assert not lock.locked("203.0.113.7", now=1000 + auth.ADDRESS_WINDOW + 1)


@pytest.mark.parametrize(
    "bad",
    ["https://evil.example/", "//evil.example", "/\\evil.example", "\\\\evil.example",
     "evil.example", "javascript:alert(1)", "/ok\r\nLocation: https://evil.example", ""],
)
def test_next_cannot_leave_the_site(client, bad):
    assert auth.safe_next(bad) == "/brief"
    assert _login(client, PASSWORD, bad).headers["location"] == "/brief"


def test_an_oversized_login_body_is_refused(client):
    assert client.post("/login", content=b"password=" + b"a" * 5000).status_code == 413


# ---- sessions

def test_tampered_forged_and_expired_sessions_are_refused(client, monkeypatch):
    _save("2026-12-30")
    good = auth.make_session()
    expiry, created, signature = good.split(".")
    longer = f"{int(expiry) + 999999}.{created}.{signature}"
    expired = auth.make_session(now=time.time() - auth.SESSION_SECONDS - 60)
    monkeypatch.setattr("app.config.settings.session_secret", "another-key")
    other_key = auth.make_session()
    monkeypatch.setattr("app.config.settings.session_secret", "test-session-secret")

    for token in (longer, expired, other_key, "garbage", "1.2", f"{expiry}.{created}.", ""):
        client.cookies.clear()
        client.cookies.set(auth.COOKIE, token)
        assert client.get("/brief").status_code == 303, token
    client.cookies.clear()
    client.cookies.set(auth.COOKIE, good)
    assert client.get("/brief").status_code == 200


def test_an_old_session_is_renewed_on_use_and_a_fresh_one_is_not(client):
    _save("2026-12-30")
    client.cookies.set(auth.COOKIE, auth.make_session())
    assert "set-cookie" not in client.get("/brief").headers
    client.cookies.clear()
    client.cookies.set(auth.COOKIE, auth.make_session(now=time.time() - auth.RENEW_AFTER - 60))
    assert auth.COOKIE in client.get("/brief").headers.get("set-cookie", "")


def test_sign_out_clears_the_cookie(signed_in):
    resp = signed_in.post("/logout")
    assert resp.status_code == 303 and resp.headers["location"] == "/"
    assert "max-age=0" in resp.headers["set-cookie"].lower()


def test_password_hash_round_trip_and_bad_hashes():
    stored = auth.hash_password("s3cret-enough")
    assert stored.startswith("scrypt$") and "s3cret" not in stored
    assert auth.verify_password("s3cret-enough", stored)
    assert not auth.verify_password("other", stored)
    for junk in ("", "plain", "scrypt$1$2", "md5$1$1$1$00$00", "scrypt$x$8$1$zz$zz"):
        assert not auth.verify_password("s3cret-enough", junk)


# ---- the brief page

def test_brief_page_shows_the_text_escaped_with_day_links(signed_in):
    _save("2026-12-28", "2026-12-29", "2026-12-30")
    newest = signed_in.get("/brief")
    assert "2026-12-30" in newest.text and "<em>Strike on Havana</em>" in newest.text
    assert "&lt;b&gt;while&lt;/b&gt;" in newest.text and "<b>while" not in newest.text
    assert 'href="/brief/2026-12-29"' in newest.text and 'href="/refs/2026-12-30"' in newest.text
    assert '<span class="off">Later</span>' in newest.text
    middle = signed_in.get("/brief/2026-12-29").text
    assert 'href="/brief/2026-12-28"' in middle and 'href="/brief/2026-12-30"' in middle
    assert signed_in.get("/brief/2026-12-01").status_code == 404
    assert signed_in.get("/brief/not-a-date").status_code == 404


def test_brief_page_with_nothing_saved_says_so(signed_in):
    resp = signed_in.get("/brief")
    assert resp.status_code == 200 and "No brief has been saved yet" in resp.text


def test_brief_body_drops_the_header_rule_and_sources_line():
    html = brief_body(BRIEF)
    assert "BRIEF —" not in html and "---" not in html and "Sources:" not in html
    assert "<h2>Numbers</h2>" in html and "<em>WTI crude oil</em>" in html
    assert "<em>Waiting game begins</em>" in html


def test_every_page_follows_the_static_app_lock(signed_in):
    _save("2026-12-30")
    pages = [signed_in.get(path).text for path in ("/", "/brief", "/refs")]
    pages.append(TestClient(app, base_url="https://testserver").get("/login").text)
    for html in pages:
        assert "viewport-fit=cover" in html and 'id="scroll"' in html
        assert "position:fixed" not in html.replace(" ", "") and "box-shadow" not in html


# ---- the store under threads

def test_store_can_be_read_and_written_from_other_threads(tmp_path):
    store = Store(tmp_path / "h.sqlite")
    store.save_brief("2026-12-30", "body", [])
    seen: list = []
    errors: list = []

    def work(n: int) -> None:
        try:
            store.save_picks(f"2026-12-{n:02d}", ["WALCL", "T10Y2Y"])
            seen.append(store.get_brief("2026-12-30")[1])
        except Exception as e:  # a thread-affinity error would land here
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(1, 9)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and seen == ["body"] * 8
    assert len(store.picks()) == 16 and store.picks(series_id="WALCL")[0] == ("2026-12-08", "WALCL")
    assert store._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    store.close()


def test_picks_for_a_day_are_replaced_by_a_second_run(tmp_path):
    store = Store(tmp_path / "h.sqlite")
    store.save_picks("2026-12-30", ["WALCL", "T10Y2Y"])
    store.save_picks("2026-12-30", ["DCOILWTICO"])
    assert store.picks("2026-12-30") == [("2026-12-30", "DCOILWTICO")]
    assert store.brief_days() == []
    store.close()
