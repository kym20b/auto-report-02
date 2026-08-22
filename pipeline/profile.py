"""2단계 — 스키마 판정·프로파일링·계산 대상 지표 판정.

CLAUDE.md 5-1절: 투입 파일은 "알려진 스키마의 새 기간 데이터"만 받는다.
스키마 판정은 컬럼명·존재 여부로만 하고 컬럼 순서는 보지 않는다.
어느 원천 테이블과도 맞지 않으면 여기서 중단하고 이유를 표시한다(추측해서 통과시키지 않는다).

이 모듈은 순수 함수만 담는다. Streamlit 세션 상태나 화면 렌더링은 app.py에서 연결한다.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


# ── 함수 1: 테이블 판정 ─────────────────────────────────────────

def judge_table(df: pd.DataFrame, schema_catalog: dict) -> dict:
    """업로드 파일의 컬럼을 schema_catalog의 각 테이블과 대조해 가장 유력한 원천을 고른다.

    일치율 = 교집합 컬럼 수 / 카탈로그 테이블의 컬럼 수 로 정의한다. 분모를 업로드
    파일 컬럼 수가 아니라 "카탈로그 쪽" 컬럼 수로 잡은 이유는, 업로드 파일에 카탈로그에
    없는 여분 컬럼이 섞여 있어도(예: 사람이 실수로 메모 컬럼을 남긴 경우) 그것 때문에
    정답 테이블의 점수가 낮아지면 안 되기 때문이다 — 반대로 "필수 컬럼이 몇 개나
    빠졌는지"는 정확히 반영해야 하므로 분모는 카탈로그 기준으로 고정한다.

    컬럼 순서는 보지 않는다(CLAUDE.md 5-1절) — set 교집합으로만 비교한다.

    일치율이 가장 높은 테이블 하나만 후보로 삼는다(동률이면 카탈로그에 먼저 등장한
    테이블). config.MIN_SCHEMA_MATCH(기본 0.8) 미달이면 "판정 불가"로 표시하되,
    후보 자체는 그대로 반환한다 — 왜 판정 불가인지(어떤 컬럼이 얼마나 빠졌는지)를
    화면에 보여줘야 하기 때문에 후보 정보를 숨기지 않는다.
    """
    upload_cols = set(df.columns.astype(str))
    best: dict | None = None

    for table_name, entry in schema_catalog.items():
        if table_name == "_meta":
            continue
        catalog_cols = [c["컬럼명"] for c in entry.get("컬럼", [])]
        catalog_col_set = set(catalog_cols)
        if not catalog_col_set:
            continue

        intersection = upload_cols & catalog_col_set
        match_rate = len(intersection) / len(catalog_col_set)

        if best is None or match_rate > best["일치율"]:
            best = {
                "테이블명": table_name,
                "일치율": match_rate,
                "누락_컬럼": [c for c in catalog_cols if c not in upload_cols],
                "추가_컬럼": sorted(upload_cols - catalog_col_set),
                "판정_가능": match_rate >= config.MIN_SCHEMA_MATCH,
            }

    if best is None:
        # schema_catalog 자체가 비어 있거나 컬럼 정보가 없는 극단적 상황.
        # 이 경우도 "추측해서 통과"시키지 않고 명시적으로 판정 불가를 반환한다.
        return {
            "테이블명": None,
            "일치율": 0.0,
            "누락_컬럼": [],
            "추가_컬럼": sorted(upload_cols),
            "판정_가능": False,
        }

    return best


# ── 함수 2: 데이터 프로파일링 ────────────────────────────────────

def _is_period_column(col_name: str) -> bool:
    name = str(col_name).lower()
    return name == "year_month" or name.endswith("_date") or name.endswith("_month")


def _detect_period_columns(df: pd.DataFrame) -> list[dict]:
    columns = []
    for col in df.columns:
        if not _is_period_column(col):
            continue
        series = df[col].dropna()
        if series.empty:
            continue
        columns.append({"컬럼": col, "최소": str(series.min()), "최대": str(series.max())})
    return columns


def _detect_grain_candidates(df: pd.DataFrame, table_info: dict | None, period_cols: list[str]) -> list[dict]:
    """행 1개가 무엇을 가리키는지(그레인) 후보를 두 가지 방법으로 좁힌다.

    1) schema_catalog의 "연결" 텍스트에 백틱으로 적힌 컬럼명 중 업로드 파일에 실제
       존재하는 것. 위키 노트가 이미 "이 컬럼이 다른 테이블과 연결되는 키"라고
       명시해 둔 것이므로 가장 근거가 확실한 단서다.
    2) customer_id는 이 카탈로그의 테이블 대부분이 기준으로 삼는 컬럼이라
       "연결" 텍스트 파싱 여부와 무관하게 항상 후보에 넣는다.

    이렇게 찾은 키 후보 각각(단독, 그리고 감지된 기간 컬럼과의 조합)에 대해
    중복 행이 있는지 검사한다. 유일하지 않다고 해서 잘못된 후보는 아니다 —
    예를 들어 usage_history는 "고객 × 월"이 그레인이므로 customer_id 단독은
    당연히 유일하지 않다. 그래서 판정하지 않고 후보와 결과만 보여준다.
    """
    connection_text = (table_info or {}).get("연결") or ""
    backtick_cols = set(re.findall(r"`([a-zA-Z0-9_]+)`", connection_text))
    key_candidates = {c for c in backtick_cols if c in df.columns}
    if "customer_id" in df.columns:
        key_candidates.add("customer_id")

    if not key_candidates:
        return []

    candidate_sets: list[list[str]] = []
    seen: set[tuple[str, ...]] = set()
    for key in sorted(key_candidates):
        combo = (key,)
        if combo not in seen:
            seen.add(combo)
            candidate_sets.append([key])
        for pcol in period_cols:
            if pcol == key:
                continue
            combo = tuple(sorted((key, pcol)))
            if combo not in seen:
                seen.add(combo)
                candidate_sets.append(sorted((key, pcol)))

    results = []
    for cols in candidate_sets:
        dup_count = int(df.duplicated(subset=cols).sum())
        results.append({"키_후보": cols, "유일함": dup_count == 0, "중복_행수": dup_count})
    return results


def profile_data(df: pd.DataFrame, table_info: dict | None) -> dict:
    """행수·컬럼수·결측·기간·그레인 후보를 계산한다. 판단이 필요한 검증(3단계)은 하지 않는다.

    결측은 0인 컬럼을 생략하고 실제로 결측이 있는 컬럼만 담는다 — 17개 컬럼짜리
    표에서 15개가 "0"이면 화면이 신호보다 잡음이 커진다.

    기간 컬럼은 이름 패턴(year_month, *_date, *_month)으로만 찾는다. 값의 실제
    의미(예: 이벤트 발생일 vs 스냅샷 기준월)까지는 판단하지 않는다 — 그건
    schema_catalog의 컬럼 설명과 위키 노트를 사람이 읽고 판단할 몫이다.
    """
    period_columns = _detect_period_columns(df)
    period_col_names = [c["컬럼"] for c in period_columns]

    missing_counts = {col: int(n) for col, n in df.isna().sum().items() if n > 0}

    return {
        "행수": len(df),
        "컬럼_수": len(df.columns),
        "결측": missing_counts,
        "기간_컬럼": period_columns,
        "그레인_후보": _detect_grain_candidates(df, table_info, period_col_names),
    }


# ── 함수 3: 계산 대상 지표 판정 ───────────────────────────────────

_METRIC_REF_RE = re.compile(r"\[\[([^\]|#]+)")


def _split_sources(source_str: str | None) -> set[str]:
    if not source_str:
        return set()
    return {part.strip() for part in str(source_str).split("+") if part.strip()}


def extract_source_tables(entry: dict, metrics_catalog: dict, seen: set[str] | None = None) -> set[str]:
    """지표가 실제로 읽는 원천 테이블 집합을 계산 구조를 따라가며 찾는다.

    계산 구조는 세 가지 모양이 있고, 모양마다 원천이 다른 곳에 적혀 있다.
    - 카운트형/금액형: 계산.원천에 테이블명이 "+"로 이어져 있다(여러 테이블 조인).
    - 비율형(예: autopay_adoption_rate): 계산.분자/분모가 그 자체로 원천·집계·조건을
      가진 하위 계산이다. 두 원천을 합쳐야 이 지표가 실제로 쓰는 테이블이 나온다.
    - 파생형(예: arpu, monthly_churn_rate, mrr_growth_rate): 계산.분자/분모/기준지표가
      원천 테이블이 아니라 다른 지표를 [[metric_id]]로 참조한다. 그 지표의 정의로
      다시 들어가야(재귀) 진짜 원천 테이블이 나온다 — 파생형 자체는 원천이 없다.

    CLAUDE.md 3절의 노트명/테이블명 불일치 문제가 여기서도 그대로 재현된다: 이 함수가
    돌려주는 이름은 위키 계산 명세에 적힌 "테이블명"이며, judge_metrics가 이를
    schema_catalog의 "테이블명"(노트명이 아니다)과 비교한다. 둘이 어긋나면 계산
    대상이 0개로 나온다 — 그래서 catalog 쪽 값을 그대로 신뢰하고 별도 매핑을
    코드에 하드코딩하지 않는다(9절 금지 항목).

    seen은 파생지표가 서로를 순환 참조하는 사고를 막기 위한 방문 집합이다.
    """
    if seen is None:
        seen = set()
    metric_id = entry.get("metric_id")
    if metric_id:
        seen.add(metric_id)

    calc = entry.get("계산") or {}
    tables: set[str] = set()

    def follow_metric_ref(text) -> None:
        for ref in _METRIC_REF_RE.findall(str(text)):
            ref = ref.strip()
            if ref in seen or ref not in metrics_catalog:
                continue
            tables.update(extract_source_tables(metrics_catalog[ref], metrics_catalog, seen))

    tables.update(_split_sources(calc.get("원천") if isinstance(calc.get("원천"), str) else None))

    for key in ("분자", "분모"):
        value = calc.get(key)
        if isinstance(value, dict):
            tables.update(_split_sources(value.get("원천")))
        elif isinstance(value, str):
            follow_metric_ref(value)

    기준지표 = calc.get("기준지표")
    if isinstance(기준지표, str):
        follow_metric_ref(기준지표)

    return tables


def _parse_range(range_str: str | None) -> tuple[str, str] | None:
    if not range_str:
        return None
    parts = str(range_str).split("~")
    if len(parts) != 2:
        return None
    start, end = parts[0].strip(), parts[1].strip()
    return (start, end) if start and end else None


def _spec_uses_missing_column(calc_spec: dict, missing_columns: set[str], table_name: str) -> str | None:
    """calc_spec(원천/집계/조인/조건 형태) 하나가 missing_columns 중 하나를 컬럼명으로
    참조하면 그 컬럼명을 돌려준다. calc_spec의 원천에 table_name이 없으면(이 업로드
    테이블을 아예 안 쓰는 하위 계산이면) 검사하지 않는다 — 다른 테이블 컬럼이 우연히
    이름이 겹쳐도 오탐하지 않기 위해서다.
    """
    원천 = calc_spec.get("원천")
    if not isinstance(원천, str):
        return None
    if table_name not in {t.strip() for t in 원천.split("+")}:
        return None

    text = " ".join(str(calc_spec.get(k, "")) for k in ("원천", "집계", "조인", "조건"))
    for col in missing_columns:
        if re.search(rf"\b{re.escape(col)}\b", text):
            return col
    return None


def find_missing_column_issue(
    entry: dict,
    metrics_catalog: dict,
    table_name: str,
    missing_columns: set[str],
    seen: set[str] | None = None,
) -> str | None:
    """이 지표가(또는 재귀적으로 의존하는 지표가) missing_columns 중 하나를 실제로 참조하면
    그 컬럼명을 돌려준다. 안 쓰면 None.

    구조는 extract_source_tables와 같은 이유로 3갈래다: 기초형은 계산 자체를,
    비율형은 분자/분모 하위 계산을, 파생형/변화율형은 참조된 지표를 재귀로 검사한다.
    누락 컬럼이 없으면(missing_columns가 비어있으면) 바로 None을 돌려준다 — 검사할 것이
    없을 때 재귀 트리를 도는 비용을 아낀다.
    """
    if not missing_columns:
        return None
    if seen is None:
        seen = set()
    metric_id = entry.get("metric_id")
    if metric_id:
        if metric_id in seen:
            return None
        seen.add(metric_id)

    calc = entry.get("계산") or {}

    col = _spec_uses_missing_column(calc, missing_columns, table_name)
    if col:
        return col

    for key in ("분자", "분모"):
        value = calc.get(key)
        if isinstance(value, dict):
            col = _spec_uses_missing_column(value, missing_columns, table_name)
            if col:
                return col
        elif isinstance(value, str):
            ref = next(iter(_METRIC_REF_RE.findall(value)), None)
            ref = ref.strip() if ref else None
            if ref and ref in metrics_catalog:
                col = find_missing_column_issue(metrics_catalog[ref], metrics_catalog, table_name, missing_columns, seen)
                if col:
                    return col

    기준지표 = calc.get("기준지표")
    if isinstance(기준지표, str):
        ref = next(iter(_METRIC_REF_RE.findall(기준지표)), None)
        ref = ref.strip() if ref else None
        if ref and ref in metrics_catalog:
            col = find_missing_column_issue(metrics_catalog[ref], metrics_catalog, table_name, missing_columns, seen)
            if col:
                return col

    return None


def judge_metrics(
    table_name: str,
    period: tuple[str, str] | None,
    metrics_catalog: dict,
    missing_columns: list[str] | None = None,
) -> list[dict]:
    """판정된 원천 테이블(table_name)과 업로드 기간(period)을 기준으로 17개 지표 각각을 분류한다.

    period는 (최소, 최대) 형태의 "YYYY-MM" 문자열 튜플이다(호출하는 쪽이
    profile_data의 기간_컬럼 결과에서 뽑아 넘긴다). 유효구간 문자열이
    "YYYY-MM ~ YYYY-MM" 형식으로 통일돼 있어(export_catalog.py로 확인됨)
    문자열 그대로 사전식 비교를 해도 날짜 비교와 결과가 같다 — 굳이
    날짜 파싱 라이브러리를 끌어오지 않는다.

    상태는 네 가지로 나뉜다.
    - "이 파일과 무관": 이 지표가 table_name을 아예 쓰지 않음.
    - "계산가능": table_name을 쓰고, 필수 컬럼이 다 있고, 업로드 기간이 지표의
      유효구간 안에 있음.
    - "유효구간 확장 필요": table_name을 쓰고 필수 컬럼도 다 있지만 업로드 기간이
      유효구간 밖 — 계산은 기술적으로 가능해도 위키의 유효구간이 갱신되기 전엔
      그 결과를 "정의된 지표값"으로 인정하지 않는다(유효구간 밖을 0으로 조용히
      처리하지 않는다는 CLAUDE.md 9절 원칙과 같은 이유).
    - "판정 불가": period/유효구간 문자열을 못 읽었거나, 이 지표(또는 재귀적으로
      의존하는 지표)가 업로드 파일에 없는 필수 컬럼을 참조함. 후자의 경우 이유에
      어느 컬럼이 없는지 적는다 — 일치율이 기준을 넘어 테이블 자체는 판정됐어도
      (config.MIN_SCHEMA_MATCH는 일부 컬럼 누락을 허용한다), 그 컬럼을 직접 쓰는
      지표까지 계산 가능한 건 아니기 때문이다.

    missing_columns는 judge_table이 돌려준 "누락_컬럼"을 그대로 받는다(비어 있으면
    이 검사를 건너뛴다).

    부분갱신여부는 원천이 2개 이상 테이블의 조인일 때 True다. 이번 업로드
    하나로는 그 지표의 원천 중 일부만 새로워졌다는 뜻이므로, "계산가능"이어도
    나머지 원천이 예전 상태 그대로일 수 있다는 걸 화면에서 따로 표시해야 한다.
    """
    missing_column_set = set(missing_columns or [])
    results = []
    for metric_id, entry in metrics_catalog.items():
        if metric_id == "_meta":
            continue

        sources = extract_source_tables(entry, metrics_catalog)
        source_list = sorted(sources)

        if table_name not in sources:
            results.append(
                {
                    "metric_id": metric_id,
                    "지표명": entry.get("지표명"),
                    "상태": "이 파일과 무관",
                    "이유": (
                        f"이 지표는 {', '.join(source_list) if source_list else '알 수 없는 원천'}만 사용하며 "
                        f"'{table_name}'을 쓰지 않음"
                    ),
                    "부분갱신여부": False,
                    "원천": source_list,
                }
            )
            continue

        is_partial = len(sources) > 1
        parsed_range = _parse_range(entry.get("유효구간"))
        missing_col = find_missing_column_issue(entry, metrics_catalog, table_name, missing_column_set)

        if missing_col:
            status = "판정 불가"
            reason = f"필수 컬럼 '{missing_col}' 없음 — 이 지표를 계산하려면 업로드 파일에 '{missing_col}' 컬럼이 있어야 함"
        elif period is None or parsed_range is None:
            status = "판정 불가"
            reason = "업로드 기간 또는 지표의 유효구간을 확인할 수 없음"
        else:
            v_start, v_end = parsed_range
            p_start, p_end = period
            if v_start <= p_start and p_end <= v_end:
                status = "계산가능"
                reason = f"업로드 기간({p_start}~{p_end})이 유효구간({entry.get('유효구간')}) 안에 있음"
            else:
                status = "유효구간 확장 필요"
                reason = (
                    f"업로드 기간({p_start}~{p_end})이 유효구간({entry.get('유효구간')}) 밖에 있음 "
                    "— 위키 정의서의 유효구간을 갱신해야 함"
                )

        if is_partial:
            reason += f" (원천 {', '.join(source_list)} 중 일부만 이번 업로드로 갱신됨)"

        results.append(
            {
                "metric_id": metric_id,
                "지표명": entry.get("지표명"),
                "상태": status,
                "이유": reason,
                "부분갱신여부": is_partial,
                "원천": source_list,
            }
        )

    return results
