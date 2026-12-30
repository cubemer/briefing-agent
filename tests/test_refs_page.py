from fastapi.testclient import TestClient

from app.delivery.refs_page import render_refs
from app.main import app
from app.memory.store import Store
from app.models import Reference

REFS = [
    Reference(section="Stories", label="Strike <on> Havana & more", url="https://www.example.com/a?x=1&y=2"),
    Reference(section="Numbers", label="Fed balance sheet (WALCL)", url="https://fred.stlouisfed.org/series/WALCL"),
    Reference(section="Paperwork", label="Schedule 13D on Target Corp", url="javascript:alert(1)"),
]


def test_page_groups_by_section_escapes_text_and_refuses_non_web_links():
    html = render_refs("2026-12-30", REFS)
    assert html.index("<h2>Stories</h2>") < html.index("<h2>Numbers</h2>") < html.index("<h2>Paperwork</h2>")
    assert "Strike &lt;on&gt; Havana &amp; more" in html
    assert 'href="https://www.example.com/a?x=1&amp;y=2"' in html
    assert '<span class="meta">example.com</span>' in html
    assert "javascript:" not in html and "Schedule 13D on Target Corp" in html
    assert "(01)" in html and "(03)" in html


def test_page_follows_the_static_app_lock():
    html = render_refs("2026-12-30", REFS)
    assert "viewport-fit=cover" in html
    assert "position:fixed" not in html.replace(" ", "")
    assert "border-radius:0" in html and "box-shadow" not in html and "gradient" not in html


def test_empty_brief_says_so():
    assert "No references were recorded" in render_refs("2026-12-30", [])


def test_routes_serve_a_day_the_latest_and_404_otherwise():
    client = TestClient(app)
    assert client.get("/refs").status_code == 404  # nothing saved yet

    store = Store()
    store.save_brief("2026-12-29", "older", REFS[:1])
    store.save_brief("2026-12-30", "newer", REFS)
    store.close()

    latest = client.get("/refs")
    assert latest.status_code == 200 and "2026-12-30" in latest.text and "Fed balance sheet" in latest.text
    older = client.get("/refs/2026-12-29")
    assert older.status_code == 200 and "Fed balance sheet" not in older.text
    assert client.get("/refs/2026-01-01").status_code == 404
    assert client.get("/refs/not-a-date").status_code == 404
