"""The redesign shell: sidebar navigation from docs/design/study-hub-redesign-preview.html.

Owner decisions (Dec 6 2026): nav drops Anki curation, Study chat, Study progress and
Question-bank imports; Practice Questions went with the quiz tools; Unmatched uploads
and Processes are reached from Lectures.
"""

import pytest
from fastapi.testclient import TestClient
from selectolax.parser import HTMLParser

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.repositories import LectureInput

PRIMARY = 'nav[aria-label="Primary navigation"]'


@pytest.fixture
def hub(tmp_path):
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            database_url=f"sqlite:///{tmp_path / 'hub.db'}",
            study_root=tmp_path / "OMS-II",
        )
    )
    lecture_id = app.state.catalog_repository.upsert_lecture(
        LectureInput("Renal", 2, 12, "Glomerular filtration", "", None)
    )
    with TestClient(app) as client:
        client.lecture_id = lecture_id  # type: ignore[attr-defined]
        yield client
    app.state.database.close()


def _page(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    return HTMLParser(response.text)


def test_sidebar_lists_exactly_the_approved_destinations(hub):
    nav = _page(hub, "/").css_first(PRIMARY)

    top_level = [link.attributes["href"] for link in nav.css("a[data-nav]")]
    assert top_level == ["/", "/lectures", "/labs", "/grades", "/boards", "/settings"]
    assert [link.text(strip=True) for link in nav.css("a[data-nav]")] == [
        "Dashboard",
        "Lectures",
        "Lab slides",
        "Grades",
        "Level 1 Hub",
        "Settings",
    ]


def test_level1_subnav_lists_all_six_level1_pages(hub):
    subnav = _page(hub, "/").css_first("#l1Subnav")

    assert [link.attributes["href"] for link in subnav.css("a")] == [
        "/boards",
        "/boards/log",
        "/boards/reports",
        "/boards/queue",
        "/boards/analytics",
        "/boards/assessments",
        "/boards/plan",
    ]
    assert subnav.css('[aria-disabled="true"]') == []
    chevron = _page(hub, "/").css_first('[aria-controls="l1Subnav"]')
    assert chevron.attributes["aria-expanded"] == "false"


def test_removed_destinations_are_not_linked_from_shell(hub):
    page = _page(hub, "/")
    shell = "".join(
        node.html or ""
        for node in page.css(".sidebar, .topbar, #command-palette, #mobile-navigation")
    )

    assert shell
    for removed in (
        "/anki",
        "/studio",
        "/study/chat",
        "/study/progress",
        "/question-bank",
        "/quarantine",
        "/review",
    ):
        assert f'href="{removed}"' not in shell
    # Unmatched uploads & processes is a Lectures destination, not a sidebar one.
    assert 'href="/processes"' not in page.css_first(PRIMARY).html


def test_active_destination_has_aria_current(hub):
    lecture = _page(hub, f"/lectures/{hub.lecture_id}").css_first(PRIMARY)
    assert [a.text(strip=True) for a in lecture.css("[aria-current]")] == ["Lectures"]

    log = _page(hub, "/boards/log").css_first(PRIMARY)
    assert [a.text(strip=True) for a in log.css("[aria-current]")] == [
        "Level 1 Hub",
        "Block Logger & Review",
    ]
    chevron = _page(hub, "/boards/log").css_first('[aria-controls="l1Subnav"]')
    assert chevron.attributes["aria-expanded"] == "true"
    assert "hidden" not in _page(hub, "/boards/log").css_first("#l1Subnav").attributes


def test_shell_loads_shell_css_before_legacy_css_with_one_version(hub):
    links = [
        node.attributes["href"]
        for node in _page(hub, "/settings").css('head link[rel="stylesheet"]')
        if node.attributes["href"].startswith("/static/")
    ]
    names = [href.split("?")[0].removeprefix("/static/") for href in links]
    versions = {href.split("?v=")[1] for href in links if "?v=" in href}

    assert names[:5] == ["reset.css", "tokens.css", "shell.css", "study-hub.css", "app.css"]
    assert len(versions) == 1


def test_command_palette_and_mobile_navigation_reach_the_same_places(hub):
    page = _page(hub, "/")
    palette = [a.attributes["href"] for a in page.css("#command-palette [data-command-item]")]
    mobile = [a.attributes["href"] for a in page.css("#mobile-navigation nav a")]

    assert palette == [
        "/", "/lectures", "/labs", "/grades", "/boards", "/settings", "/processes", "/uploads"
    ]
    assert mobile == ["/", "/lectures", "/labs", "/grades", "/boards", "/settings", "/uploads"]
    search = page.css_first(".sidebar [data-open-dialog='command-palette']")
    assert search is not None


def test_level1_pages_render_inside_the_shell(hub):
    for path in ("/boards", "/boards/log", "/boards/queue", "/boards/plan"):
        page = _page(hub, path)
        assert page.css_first(".app .sidebar") is not None
    assert hub.get("/boards/strengths").status_code == 404


def test_dashboard_has_redesign_cards(hub):
    response = hub.get("/")
    page = HTMLParser(response.text)

    assert "Upload lecture materials" in response.text
    assert "Recent lectures" in response.text
    assert "Level 1 Hub" in page.css_first(".card-ai").text()
    assert "Practice questions" not in response.text
    assert page.css_first(".card-ai a").attributes["href"] == "/boards"
    assert page.css_first(".topbar h1").text(strip=True) == "Dashboard"


def test_lecture_library_links_unmatched_and_processes(hub):
    page = _page(hub, "/lectures")

    link = next(a for a in page.css("a") if "Uploads & processing" in a.text())
    assert link.attributes["href"] == "/processes"
    assert page.css_first(".topbar h1").text(strip=True) == "Lecture library"


def test_processes_page_lists_decisions_before_processes(hub):
    """Part C4: unmatched uploads, replacements and import issues live on /processes."""
    page = _page(hub, "/processes")

    assert page.css_first(".topbar h1").text(strip=True) == "Uploads & processing"
    sections = [node.attributes.get("id") for node in page.css(".uploads-hub > section")]
    assert sections.index("decisions") < sections.index("processes")
    assert page.css_first("[data-processes]") is not None


@pytest.mark.parametrize(
    ("old", "anchor"),
    [("/quarantine", "/processes#unmatched"), ("/review", "/processes#replacements")],
)
def test_quarantine_and_review_redirect_to_processes(hub, old, anchor):
    response = hub.get(old, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == anchor


def test_shell_css_bridges_old_components():
    """Part C1: pages still built from study-hub.css components take the preview's look."""
    from pathlib import Path

    import oms_hub.web

    css = (Path(oms_hub.web.__file__).parent / "static" / "shell.css").read_text()
    bridge = css[css.index("/* ---- Part C:") :]
    for rule in (
        "--brand: var(--blue);",
        "--card: var(--bg-page);",
        ".main .sh-btn {",
        ".main .sh-card {",
        ".main .sh-pill--ok",
        ".hub .mini-stats",
        ".hub .setting-line",
        ".hub .progress-bar",
    ):
        assert rule in bridge, rule


@pytest.mark.parametrize(
    ("path", "title"),
    [
        ("/settings", "Settings"),
        ("/uploads", "Upload lecture materials"),
        ("/lectures/exams/2/passes?subject=Renal", "Exam 2 passes"),
    ],
)
def test_restyled_pages_title_in_topbar(hub, path, title):
    """Part C5: the topbar carries the title; no page draws the old in-page header."""
    page = _page(hub, path)

    assert page.css_first(".topbar h1").text(strip=True) == title
    assert len(page.css("h1")) == 1
    assert page.css_first(".main .hub") is not None
    assert page.css_first(".sh-title") is None
