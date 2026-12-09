import json
import re
from types import SimpleNamespace

from fastapi.testclient import TestClient

from oms_hub.app import create_app
from oms_hub.config import Settings
from oms_hub.models import LectureModel


def test_quarantine_shares_one_catalog_and_keeps_single_lecture_assignment(tmp_path):
    """Unmatched uploads render on the Uploads & processing page (Part C4)."""
    app = create_app(
        Settings(
            _env_file=None,
            data_dir=tmp_path / "data",
            database_url=f"sqlite:///{tmp_path / 'picker.db'}",
            study_root=tmp_path / "OMS-II",
        )
    )
    with app.state.database.session() as session:
        session.add(
            LectureModel(
                id=42,
                subject="Neuro",
                exam_number=2,
                lecture_number=7,
                topic="Reflexes </script>",
            )
        )
    items = [
        SimpleNamespace(
            id=str(index),
            kind=SimpleNamespace(value="slides"),
            original_filename=f"deck{index}.pdf",
            size_bytes=12,
            evidence=[],
            lecture_id=None,
            state=SimpleNamespace(value="quarantined"),
        )
        for index in range(2)
    ]
    assignments = []
    with TestClient(app) as client:
        app.state.ingestion_repository = SimpleNamespace(
            list_quarantined=lambda: items, can_delete_unmatched=lambda item: True
        )
        app.state.ingestion_service = SimpleNamespace(
            assign=lambda item, lecture: assignments.append((item, lecture))
        )
        redirect = client.get("/quarantine", follow_redirects=False)
        assert redirect.headers["location"] == "/processes#unmatched"
        page = client.get("/processes")
        assert page.status_code == 200
        assert page.text.count("data-lecture-picker") == 2
        assert page.text.count('<script id="quarantine-lecture-catalog"') == 1
        assert page.text.count("Reflexes") == 1
        assert "Reflexes </script>" not in page.text
        catalog = json.loads(
            re.search(
                r'<script id="quarantine-lecture-catalog" '
                r'type="application/json">(.*?)</script>',
                page.text,
                re.S,
            ).group(1)
        )
        assert catalog[0]["id"] == 42 and catalog[0]["course"] == "Neuro"
        assert catalog[0]["exam"] == 2
        result = client.post(
            "/quarantine/0/assign",
            data={"lecture_id": "42", "csrf_token": client.cookies.get("study_hub_csrf", "")},
            follow_redirects=False,
        )
        assert result.status_code == 303
        assert result.headers["location"] == "/processes#unmatched"
        assert assignments == [("0", 42)]
