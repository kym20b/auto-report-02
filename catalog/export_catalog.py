"""위키(my-wiki-02) → JSON 카탈로그 export.

06_metrics/*.md   → metrics_catalog.json
02_data/*.md      → schema_catalog.json
04_insights/*.md  → insights_catalog.json

앱은 이 세 JSON만 읽는다 (CLAUDE.md 3절). 위키 노트를 앱 코드에서 직접 읽지 않으며,
지표 정의·노트명↔테이블명 매핑을 코드에 하드코딩하지 않는다 — 여기서 위키를 그대로
스냅샷 뜰 뿐이다.

실행: python catalog/export_catalog.py
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
HEADING_RE = re.compile(r"(?m)^##\s+(.+?)\s*$")
H1_RE = re.compile(r"(?m)^#\s+(.+?)\s*$")
INSIGHT_LINK_RE = re.compile(r"\[\[(i-\d+-[^\]|#]+)")
STRIKETHROUGH_RE = re.compile(r"~~[^~]+~~")

NAME_ALIASES = {"컬럼명"}
TYPE_ALIASES = {"타입"}
DESC_ALIASES = {"설명", "의미"}


# ── 공통: 프론트매터·섹션 파싱 ────────────────────────────────

def parse_frontmatter(text: str) -> tuple[dict | None, str, str | None]:
    """(frontmatter_dict, body, 에러메시지) 반환. 실패 시 dict는 None."""
    m = FRONTMATTER_RE.match(text)
    if not m:
        return None, text, "프론트매터 없음 (---로 시작하지 않음)"
    raw_fm, body = m.group(1), m.group(2)
    try:
        fm = yaml.safe_load(raw_fm)
    except yaml.YAMLError as e:
        return None, body, f"YAML 파싱 실패: {e}"
    if not isinstance(fm, dict):
        return None, body, "프론트매터가 딕셔너리 형태가 아님"
    return fm, body, None


def split_sections(body: str) -> list[tuple[str, str]]:
    """본문을 '## 제목' 기준으로 (제목, 내용) 목록으로 쪼갠다."""
    matches = list(HEADING_RE.finditer(body))
    sections = []
    for i, m in enumerate(matches):
        title = m.group(1)
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        sections.append((title, body[start:end].strip()))
    return sections


def find_section(sections: list[tuple[str, str]], predicate) -> str | None:
    for title, content in sections:
        if predicate(title):
            return content
    return None


# ── metrics_catalog ───────────────────────────────────────────

def export_metrics() -> dict:
    src_dir = config.WIKI_PATH / "06_metrics"
    catalog: dict = {}
    read_files: list[str] = []
    skipped: list[tuple[str, str]] = []
    insight_ref_counts: dict[str, int] = {}

    for path in sorted(src_dir.glob("*.md")):
        if path.name.startswith("_") or path.stem.lower() == "readme":
            continue
        read_files.append(path.name)

        text = path.read_text(encoding="utf-8")
        fm, body, err = parse_frontmatter(text)
        if err:
            skipped.append((path.name, err))
            continue

        metric_id = fm.get("metric_id")
        if not metric_id:
            skipped.append((path.name, "프론트매터에 metric_id 없음"))
            continue

        sections = split_sections(body)
        unanswerable = find_section(sections, lambda t: re.search(r"답할\s*수\s*없", t) is not None)

        # 본문(프론트매터 제외)에서 [[i-XXX-...]] 형태의 인사이트 링크를 찾는다.
        # source_question 등 프론트매터 필드는 q-XXX를 가리키지 i-XXX가 아니라서
        # body만 봐도 섞일 일이 없지만, "본문에서 찾는다"는 요청 그대로 body만
        # 스캔한다 — 인사이트 카탈로그(insight_id)와 같은 키 형식으로 맞춘다.
        insight_refs = sorted(set(INSIGHT_LINK_RE.findall(body)))
        insight_ref_counts[metric_id] = len(insight_refs)

        entry = dict(fm)
        entry["답할_수_없는_것"] = unanswerable
        entry["관련인사이트_본문링크"] = insight_refs
        catalog[metric_id] = entry

    print(f"[metrics] 읽음 {len(read_files)}개, 포함 {len(catalog)}개, 건너뜀 {len(skipped)}개")
    for name, reason in skipped:
        print(f"  - 건너뜀: {name} ({reason})")

    print("[metrics] 지표별 본문 인사이트 링크 개수:")
    for metric_id in sorted(insight_ref_counts):
        print(f"  - {metric_id}: {insight_ref_counts[metric_id]}개")

    return {
        "_meta": {
            "생성일시": datetime.now().isoformat(timespec="seconds"),
            "원천_위키_경로": str(config.WIKI_PATH),
            "항목_개수": len(catalog),
        },
        **catalog,
    }


# ── insights_catalog ────────────────────────────────────────────

def export_insights() -> dict:
    src_dir = config.WIKI_PATH / "04_insights"
    catalog: dict = {}
    read_files: list[str] = []
    skipped: list[tuple[str, str]] = []

    for path in sorted(src_dir.glob("*.md")):
        if path.name.startswith("_") or path.stem.lower() == "readme":
            continue
        read_files.append(path.name)

        text = path.read_text(encoding="utf-8")
        fm, body, err = parse_frontmatter(text)
        if err:
            skipped.append((path.name, err))
            continue

        insight_id = path.stem

        h1_match = H1_RE.search(body)
        제목 = h1_match.group(1).strip() if h1_match else insight_id

        sections = split_sections(body)
        시사점 = find_section(sections, lambda t: t.strip() == "시사점")
        시사점_출처 = "시사점"
        if 시사점 is None:
            시사점 = find_section(sections, lambda t: t.strip() == "해석")
            시사점_출처 = "해석"

        entry = dict(fm)
        entry["제목"] = 제목
        entry["시사점"] = 시사점
        entry["시사점_출처"] = 시사점_출처 if 시사점 is not None else None
        catalog[insight_id] = entry

    print(f"[insights] 읽음 {len(read_files)}개, 포함 {len(catalog)}개, 건너뜀 {len(skipped)}개")
    for name, reason in skipped:
        print(f"  - 건너뜀: {name} ({reason})")

    return {
        "_meta": {
            "생성일시": datetime.now().isoformat(timespec="seconds"),
            "원천_위키_경로": str(config.WIKI_PATH),
            "항목_개수": len(catalog),
        },
        **catalog,
    }


# ── schema_catalog ────────────────────────────────────────────

def split_table_row(line: str) -> list[str]:
    parts = line.strip().split("|")
    if parts and parts[0].strip() == "":
        parts = parts[1:]
    if parts and parts[-1].strip() == "":
        parts = parts[:-1]
    return [p.strip() for p in parts]


def clean_cell(cell: str) -> str:
    return cell.replace("`", "").strip()


def find_header_index(header_cells: list[str], aliases: set[str]) -> int | None:
    for i, c in enumerate(header_cells):
        if c.strip() in aliases:
            return i
    return None


def parse_column_table(section_text: str) -> tuple[list[dict], list[str]]:
    """'## 컬럼' / '## 컬럼 정의 표' 절의 마크다운 표를 파싱한다.

    반환: (컬럼 목록, 이 노트에 대한 경고 목록)
    """
    table_lines = [ln for ln in section_text.splitlines() if ln.strip().startswith("|")]
    warnings: list[str] = []

    if len(table_lines) < 2:
        return [], ["컬럼 표를 찾지 못함"]

    header_cells = split_table_row(table_lines[0])
    name_idx = find_header_index(header_cells, NAME_ALIASES)
    type_idx = find_header_index(header_cells, TYPE_ALIASES)
    desc_idx = find_header_index(header_cells, DESC_ALIASES)

    if name_idx is None:
        return [], [f"'컬럼명' 헤더를 찾지 못함 (헤더: {header_cells})"]

    columns: list[dict] = []
    for line in table_lines[2:]:  # [1]은 구분선(---)
        raw_cells = split_table_row(line)
        if len(raw_cells) <= name_idx:
            continue

        if any(STRIKETHROUGH_RE.search(c) for c in raw_cells):
            warnings.append(f"취소선 행 건너뜀: {raw_cells}")
            continue
        if any(("→" in c) or ("실물명" in c) for c in raw_cells):
            warnings.append(f"편집 표시(화살표/실물명) 섞인 셀 — 건너뜀: {raw_cells}")
            continue

        name = clean_cell(raw_cells[name_idx])
        if not name:
            continue
        type_ = clean_cell(raw_cells[type_idx]) if type_idx is not None and type_idx < len(raw_cells) else ""
        desc = clean_cell(raw_cells[desc_idx]) if desc_idx is not None and desc_idx < len(raw_cells) else ""
        columns.append({"컬럼명": name, "타입": type_, "설명": desc})

    return columns, warnings


def resolve_table_name(note_name: str, fm: dict) -> tuple[str, bool]:
    bq_table = fm.get("bq_table")
    if bq_table:
        return str(bq_table).strip(), False

    base = note_name
    if base.startswith("data_"):
        base = base[len("data_"):]
    if base.endswith(".csv"):
        base = base[: -len(".csv")]
    return base, True


def export_schema() -> dict:
    src_dir = config.WIKI_PATH / "02_data"
    catalog: dict = {}
    read_files: list[str] = []
    skipped: list[tuple[str, str]] = []
    notes_needing_cleanup: dict[str, list[str]] = {}

    for path in sorted(src_dir.glob("*.md")):
        if path.stem.lower() == "readme":
            continue
        read_files.append(path.name)

        text = path.read_text(encoding="utf-8")
        fm, body, err = parse_frontmatter(text)
        if err:
            skipped.append((path.name, err))
            continue

        note_name = fm.get("data") or path.stem
        table_name, estimated = resolve_table_name(note_name, fm)

        sections = split_sections(body)
        column_section = find_section(
            sections, lambda t: re.match(r"^컬럼(\s|$)", t.strip()) is not None
        )
        connection_section = find_section(
            sections, lambda t: t.strip().startswith("연결")
        )

        if column_section is None:
            skipped.append((path.name, "'## 컬럼' 절을 찾지 못함"))
            continue

        columns, warnings = parse_column_table(column_section)
        if warnings:
            notes_needing_cleanup[note_name] = warnings

        if table_name in catalog:
            print(f"  ! 테이블명 충돌: '{table_name}' — {note_name}가 기존 항목을 덮어씀")

        catalog[table_name] = {
            "노트명": note_name,
            "테이블명": table_name,
            "테이블명_추정": estimated,
            "컬럼": columns,
            "연결": connection_section,
        }

    print(f"[schema] 읽음 {len(read_files)}개, 포함 {len(catalog)}개, 건너뜀 {len(skipped)}개")
    for name, reason in skipped:
        print(f"  - 건너뜀: {name} ({reason})")

    if notes_needing_cleanup:
        print("[schema] 정리가 필요한 노트:")
        for note_name, warnings in notes_needing_cleanup.items():
            print(f"  - {note_name}")
            for w in warnings:
                print(f"      · {w}")

    return {
        "_meta": {
            "생성일시": datetime.now().isoformat(timespec="seconds"),
            "원천_위키_경로": str(config.WIKI_PATH),
            "항목_개수": len(catalog),
        },
        **catalog,
    }


# ── 실행 ──────────────────────────────────────────────────────

def main() -> None:
    if config.WIKI_PATH is None:
        print("오류: 위키 경로가 설정되지 않았습니다. config.py의 WIKI_PATH를 확인하세요.")
        sys.exit(1)

    insights_catalog = export_insights()
    print()
    metrics_catalog = export_metrics()
    schema_catalog = export_schema()

    config.CATALOG_DIR.mkdir(parents=True, exist_ok=True)
    config.INSIGHTS_CATALOG_PATH.write_text(
        json.dumps(insights_catalog, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    config.METRICS_CATALOG_PATH.write_text(
        json.dumps(metrics_catalog, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    config.SCHEMA_CATALOG_PATH.write_text(
        json.dumps(schema_catalog, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )

    n_insights = insights_catalog["_meta"]["항목_개수"]
    n_metrics = metrics_catalog["_meta"]["항목_개수"]
    n_tables = schema_catalog["_meta"]["항목_개수"]
    print(f"\n완료: insights {n_insights}개 / metrics {n_metrics}개 / tables {n_tables}개")
    print(f"  → {config.INSIGHTS_CATALOG_PATH}")
    print(f"  → {config.METRICS_CATALOG_PATH}")
    print(f"  → {config.SCHEMA_CATALOG_PATH}")


if __name__ == "__main__":
    main()
