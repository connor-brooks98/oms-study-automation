---
title: COMLEX Level 1 Study Hub — MVP 2 Technical Specification
phase: MVP 2 (Evidence, Blueprint & Assessments)
target_deadline: 2027-02-25 (Before Feb 26 TrueLearn Midterm)
status: planned
---

# MVP 2 Technical Spec: Analytics, Feb 2025 Blueprint & Assessment Log

> Implementation plan: `docs/superpowers/plans/2026-12-08-level1-mvp2-analytics-assessments.md`.

## 1. Objective & Scope
Turn the blocks and missed QIDs logged in MVP 1 into **honest, actionable study decisions** before the **February 26 TrueLearn Midterm**. MVP 2 adds two pages (`/boards/analytics` and `/boards/assessments`) while enforcing strict statistical honesty (no blind pooling, no fake pass probabilities, and explicit low-sample warnings).

---

## 2. Database Schema Additions (`002_boards_mvp2.sql`)

```sql
-- 1. Assessments & Clearance Gates
CREATE TABLE assessment (
    id                 TEXT PRIMARY KEY,           -- UUIDv4
    name               TEXT NOT NULL,              -- e.g., 'TrueLearn Midterm', 'Baseline COMSAE', 'Benchmark COMSAE #1'
    exam_type          TEXT NOT NULL CHECK (exam_type IN ('truelearn_midterm', 'comsae', 'uworld_sa', 'other')),
    exam_date          TEXT NOT NULL,              -- YYYY-MM-DD
    score_value        REAL,                       -- NULL if scheduled/not yet taken
    score_unit         TEXT NOT NULL CHECK (score_unit IN ('percent', 'comsae_3digit')),
    target_threshold   REAL NOT NULL,              -- 50 (Midterm), 400 (Baseline), 450 (Clearance)
    blueprint_version  TEXT NOT NULL DEFAULT '2025-02',
    breakdown_json     TEXT,                       -- JSON storing NBOME Dim 1 & Dim 2 performance bars
    clearance_status   TEXT NOT NULL DEFAULT 'pending'
                       CHECK (clearance_status IN ('pending', 'cleared', 'remediation', 'not_applicable')),
    notes              TEXT,
    created_at         TEXT NOT NULL
);

-- 2. Optional Blueprint Dimension Columns on missed_question
ALTER TABLE missed_question ADD COLUMN blueprint_version TEXT DEFAULT '2025-02';
ALTER TABLE missed_question ADD COLUMN dim1_competency TEXT;
ALTER TABLE missed_question ADD COLUMN dim2_presentation TEXT;
```

### Seeded Assessment Milestones
Pre-seed three rows (editable):
1. `TrueLearn Midterm` — `2027-02-26`, `percent`, threshold `50`.
2. `Baseline COMSAE` — `2027-04-26`, `comsae_3digit`, threshold `400`.
3. `Benchmark COMSAE #1` — `2027-05-24`, `comsae_3digit`, threshold `450`, `clearance_status = 'pending'`.

---

## 3. Feb 2025 NBOME Blueprint Reference (`blueprint_2025_02.json`)
Store a versioned static JSON file in the Study Hub backend. **Do not** merge Dimension 1 and Dimension 2 into a single 100% pie chart—NBOME publishes them as two independent sets of **minimum** percentages.

* **Dimension 1 — Competency Domains (7 domains):**
  * `opp_omt`: Osteopathic Principles, Practice & OMT (min 12%)
  * `patient_care`: Osteopathic Patient Care & Procedural Skills (min 6%)
  * `knowledge_app`: Application of Knowledge (min 60%)
  * `pbl`: Practice-Based Learning & Improvement (min 4%)
  * `communication`: Communication (min 3%)
  * `professionalism`: Professionalism (min 3%)
  * `systems_practice`: Systems-Based Practice (min 2%)
* **Dimension 2 — Clinical Presentations (10 categories):**
  * `msk` (13%), `community_health` (12%), `neuro_psych` (10%), `gi_nutrition` (10%), `cardio_heme` (10%), `respiratory` (10%), `human_dev_repro` (5%), `endocrine` (5%), `gu_renal_breast` (5%), `integumentary` (5%).
* **System-to-Presentation Rollup Map:** Maps MVP 1 `system_tag` values (e.g., `Cardio`, `Heme/Onc` → `cardio_heme`; `MSK` → `msk`) to Dimension 2 automatically, while `is_omm = 1` rolls up to `opp_omt` in Dimension 1. Unmapped or untagged items explicitly appear under `Unknown`.

---

## 4. Analytics Aggregation & Honesty Rules
1. **No Blind Pooling:**
   * Default filter on `/boards/analytics`: `pass_type = 'first_pass'`, `timing_mode = 'timed'`, `selection_mode = 'mixed'`.
   * Explicit filter chips let you toggle `TrueLearn` vs. `UWorld`, `Targeted` vs. `Mixed`, and `All` vs. `Last 30 Days`.
2. **Sample-Size Guardrails:**
   * `< 10` logged questions in a cell/topic → muted styling + `Low N` badge (excluded from "Top 3 Weak Topics" ranking).
   * `10–19` questions → `Provisional` badge.
   * `≥ 20` questions → full confidence styling.
3. **Logging Coverage Honesty:**
   * Display a prominent header metric: **`QID Logging Coverage: X% of blocks`** (percentage of completed blocks that have at least one missed QID logged, excluding 100%-correct blocks).
4. **Dedicated OMM Row:**
   * Pin an **OMM / OPP** summary row at the top of the analytics page showing weekly OMM misses, OMM-tagged blocks, and error-type split so OMM's 12% minimum never gets diluted across organ systems.
5. **No Predictive Scoring:**
   * Never display a "Predicted COMSAE Score" or "Pass Probability %". Show actual first-pass timed-mixed accuracy trends and actual assessment scores.

---

## 5. Backend API Specification (MVP 2)

| Endpoint | Method | Purpose | Response Contract |
| :--- | :--- | :--- | :--- |
| `/api/boards/analytics/summary` | `GET` | Powers `/boards/analytics` | Query params: `provider`, `selection_mode`, `timing_mode`, `pass_type`, `days`. Returns: `logging_coverage_pct`, `omm_row`, `system_discipline_grid` (miss counts + sample-size tier), `error_type_trend` (weekly counts of `knowledge`, `reasoning`, `test_taking`), `top_weak_topics` (ranked by recurrence across ≥2 blocks with AMBOSS search URLs). |
| `/api/boards/analytics/blueprint` | `GET` | Coarse Blueprint tables | Returns `blueprint_version: "2025-02"`, `dim1_table` (7 domains + Unknown), and `dim2_table` (10 presentations + Unknown) with miss counts, block-level exposure, and official minimum % context. |
| `/api/boards/assessments` | `GET` / `POST` | List or create assessments | Full CRUD for `assessment` rows. |
| `/api/boards/assessments/{id}` | `PATCH` / `DELETE` | Log score / clearance | Updates `score_value`, `breakdown_json`, `clearance_status` (manual only), and `notes`. |

---

## 6. Frontend Pages (MVP 2)

1. **`/boards/analytics` (Strengths & Blueprint):**
   * **Filter Bar:** Bank (`All`/`TrueLearn`/`UWorld`), Mode (`Timed Mixed` default / `Targeted`), Timeframe (`All`/`30d`/`14d`), and `QID Coverage %` pill.
   * **Pinned OMM Row:** Weekly OMM miss count + quick link to Dirty Medicine OMM / AnKing OMM tag.
   * **Top 3 Actionable Weak Topics:** Ranked cards (requiring recurrence across ≥2 blocks) with 1-click **Search AMBOSS Library** link (`https://next.amboss.com/us/search?q=<topic>`).
   * **System × Discipline Grid:** Compact matrix showing miss counts and `Low N` / `Provisional` badges.
   * **Error-Type Trend Chart:** Stacked bar chart by week (`Knowledge` vs. `Reasoning` vs. `Test-Taking`).
   * **Coarse Blueprint Tables:** Two side-by-side tables (Dim 1 Competency Domains, Dim 2 Clinical Presentations) with official minimum % reference column and `Unknown` row.
2. **`/boards/assessments` (Assessments & Clearance):**
   * **Clearance Banner:** Shows current `clearance_status` (`Pending`, `Cleared`, or `Remediation`), `preferred_exam_date`, and `booked_exam_date`.
   * **Score Trend Chart:** Line/step chart plotting COMSAE scores against the **400 Baseline** and **450 Clearance** horizontal threshold lines.
   * **Assessment Cards:** Expandable cards for Feb 26, Apr 26, May 24, and any self-assessments, with a clean form to input score, NBOME domain/presentation bar ratings (`Low`/`Borderline`/`High`), and remediation notes.

---

## 7. MVP 2 Acceptance Criteria
* [ ] Default analytics view never mixes `targeted` and `timed mixed` blocks unless explicitly toggled.
* [ ] Cells with `<10` observations clearly display `Low N` and do not hijack the "Top 3 Weak Topics" list.
* [ ] OMM misses appear in the pinned OMM row even when tagged under an organ system (e.g., `GI` + `is_omm = 1`).
* [ ] Logging a COMSAE score ≥450 does **not** automatically flip `clearance_status` to `cleared` (requires explicit user confirmation of school authorization).