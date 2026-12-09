from __future__ import annotations

from typing import get_args

import pytest

from oms_hub.boards.blueprint import dim1_for, dim2_for, load_blueprint
from oms_hub.boards.models import DIM1_CODES, DIM2_CODES
from oms_hub.boards.schemas import SystemTag


def test_blueprint_minimums_match_the_spec() -> None:
    bp = load_blueprint()
    assert bp.version == "2025-02"
    assert {c.code: c.min_pct for c in bp.dim1} == {
        "opp_omt": 12,
        "patient_care": 6,
        "knowledge_app": 60,
        "pbl": 4,
        "communication": 3,
        "professionalism": 3,
        "systems_practice": 2,
    }
    assert {c.code: c.min_pct for c in bp.dim2} == {
        "msk": 13,
        "community_health": 12,
        "neuro_psych": 10,
        "gi_nutrition": 10,
        "cardio_heme": 10,
        "respiratory": 10,
        "human_dev_repro": 5,
        "endocrine": 5,
        "gu_renal_breast": 5,
        "integumentary": 5,
    }
    assert sum(c.min_pct for c in bp.dim1) == 90
    assert sum(c.min_pct for c in bp.dim2) == 85
    assert all(c.label for c in (*bp.dim1, *bp.dim2))


def test_codes_match_the_database_check_tuples() -> None:
    bp = load_blueprint()
    assert tuple(c.code for c in bp.dim1) == DIM1_CODES
    assert tuple(c.code for c in bp.dim2) == DIM2_CODES


def test_every_system_tag_has_a_dim2_rollup() -> None:
    bp = load_blueprint()
    tags = get_args(SystemTag)
    assert set(tags) == set(bp.system_to_dim2)
    valid = {*DIM2_CODES, "unknown"}
    for tag in tags:
        assert dim2_for(tag, None) in valid
    assert dim2_for("Cardio", None) == "cardio_heme"
    assert dim2_for("Heme/Onc", None) == "cardio_heme"
    assert dim2_for("Renal", None) == "gu_renal_breast"
    assert dim2_for("Neuro", None) == "neuro_psych"
    assert dim2_for("Psych", None) == "neuro_psych"
    for tag in ("Immuno", "Multisystem", "Unknown"):
        assert dim2_for(tag, None) == "unknown"
    assert dim2_for("NotATag", None) == "unknown"


def test_omm_rolls_up_to_opp_omt_and_override_wins() -> None:
    assert dim1_for(True, "Path", None) == "opp_omt"
    assert dim1_for(False, "OMM", None) == "opp_omt"
    assert dim1_for(False, "Path", None) == "unknown"
    assert dim1_for(True, "OMM", "pbl") == "pbl"
    assert dim2_for("Cardio", "msk") == "msk"
    assert dim2_for("Unknown", "endocrine") == "endocrine"


def test_unknown_version_is_refused() -> None:
    with pytest.raises(ValueError, match="1999-01"):
        load_blueprint("1999-01")
