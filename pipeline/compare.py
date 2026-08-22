"""3단계 검증 준비 — 당월과 전월 계산 결과를 비교한다.

CLAUDE.md 6절의 "전월 대비 이상 변동" 자동 검증 항목에 쓸 데이터를 만든다.
전월 데이터가 없으면(예: usage_history의 시작월인 2024-01을 업로드한 경우)
0으로 채우지 않고 "비교 불가"로 남긴다 — CLAUDE.md 9절: 유효구간 밖·값 없음을
0으로 조용히 처리하지 않는다는 원칙과 같다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
from google.cloud import bigquery

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from pipeline import calculate  # noqa: E402


# ── 함수 1: 전월 계산 ─────────────────────────────────────────

def previous_month(period: str) -> str:
    """"YYYY-MM" 문자열을 한 달 전으로 옮긴다.

    1월의 전월은 전년도 12월이다 — 단순히 월에서 1을 빼면 "2025-00"처럼
    존재하지 않는 달이 나오므로, 1월일 때만 연도를 내리고 12월로 되돌린다.
    """
    year, month = (int(p) for p in period.split("-"))
    if month == 1:
        year, month = year - 1, 12
    else:
        month -= 1
    return f"{year:04d}-{month:02d}"


# ── 함수 2: 전월 값 계산 ────────────────────────────────────────

def _load_metrics_catalog() -> dict:
    return json.loads(config.METRICS_CATALOG_PATH.read_text(encoding="utf-8"))


def calc_previous(metric_ids: list[str], prev_period: str, client: bigquery.Client) -> pd.DataFrame:
    """metric_ids가 가리키는 지표들을 prev_period("YYYY-MM" 전월)에 대해 계산한다.

    pipeline/calculate.py의 calculate()를 그대로 재사용한다. 다만 이번 실행의
    스테이징이 아니라 **전월의 원본 데이터**를 계산하는 것이므로 두 가지가 다르다.

    - staging_map={}로 넘긴다: 전월 데이터는 이번 업로드가 아니라 이미 BigQuery
      원본 테이블에 있다. 스테이징 테이블로 치환하면 오히려 이번 업로드(당월분)
      데이터만 담긴 스테이징을 전월 조회에 잘못 쓰게 된다.
    - override=False로 넘긴다: 전월 비교는 부차적 목적이라, 유효구간 확장을
      한 번 더 승인받을 이유가 없다. 전월이 유효구간 밖이면 그대로
      status="유효구간 밖"으로 두고, 뒤의 compare()가 이걸 "비교 불가"로
      번역한다(0으로 채우지 않는다).

    metrics_to_run은 metrics_catalog 전체를 넘긴다(calculate.calculate()의
    문서화된 안전한 호출법과 동일한 이유) — metric_ids만 골라 넘기면 파생
    지표가 재귀로 의존하는 기초 지표를 못 찾아 계산오류가 날 수 있다. 계산이
    끝난 뒤 요청받은 metric_ids로만 필터링해서 돌려준다.
    """
    metrics_catalog = _load_metrics_catalog()
    metrics_to_run = [m for k, m in metrics_catalog.items() if k != "_meta"]

    result_df = calculate.calculate(metrics_to_run, (prev_period, prev_period), {}, client, override=False)

    return result_df[result_df["metric_id"].isin(metric_ids)].reset_index(drop=True)


# ── 함수 3: 비교 ─────────────────────────────────────────────

_RESULT_COLUMNS = [
    "metric_id",
    "지표명",
    "유형",
    "당월",
    "전월",
    "절대변화",
    "상대변화율",
    "퍼센트포인트변화",
    "비교상태",
]


def _missing_reason(label: str, value, status) -> str | None:
    """value가 없을 때만 이유 문자열을 돌려준다. status가 NaN이면(즉 그 metric_id
    자체가 이 DataFrame에 없었으면) "지표 없음"으로, status가 있으면(유효구간 밖·
    계산오류 등) 그 status를 그대로 이유로 쓴다.
    """
    if pd.notna(value):
        return None
    if pd.isna(status):
        return f"{label} 지표 없음"
    return f"{label} {status}"


def compare(current_df: pd.DataFrame, previous_df: pd.DataFrame) -> pd.DataFrame:
    """당월 계산 결과와 전월 계산 결과를 metric_id로 조인해 비교한다.

    두 DataFrame 모두 calculate.calculate()가 돌려주는 모양(metric_id, 지표명,
    유형, value, status 등을 포함)이어야 한다. 당월은 calculate.calculate()로,
    전월은 이 모듈의 calc_previous()로 만든 것을 그대로 넘기면 된다.

    outer join을 쓴다 — 당월·전월 중 한쪽에만 있는 metric_id도 놓치지 않고
    "비교 불가"로 보여주기 위해서다(같은 metric_ids로 당월·전월을 계산했다면
    보통은 발생하지 않지만, 방어적으로 처리한다).

    전월 값이 없는 이유(전월 지표 자체가 없음 / 유효구간 밖 / 계산오류 등)를
    status에서 그대로 가져와 "비교상태"에 적는다. 그냥 "비교 불가"라고만 하면
    위키 유효구간 문제인지 진짜 계산 실패인지 나중에 구분할 수 없다.

    상대변화율 = (당월-전월)/전월*100. 전월이 0이면 나눌 수 없으므로 None —
    0으로 나누는 대신 "계산할 수 없음"을 값 자체로 남긴다.

    퍼센트포인트변화는 유형이 정확히 "비율형"인 지표에만 계산한다. 이 함수는
    metrics_catalog를 받지 않으므로(주어진 시그니처에 없다) 계산 구조까지 보고
    판별할 수 없다 — 그래서 "파생형"으로 분류된 비율성 지표(예:
    monthly_churn_rate, mrr_growth_rate)는 여기서는 퍼센트포인트변화가 None으로
    남는다. app.py의 _display_kind처럼 구조 기반 판별이 필요하면 metrics_catalog를
    받는 버전이 따로 필요하다.
    """
    keep = ["metric_id", "지표명", "유형", "value", "status"]
    cur = current_df[[c for c in keep if c in current_df.columns]]
    prev = previous_df[[c for c in keep if c in previous_df.columns]]

    merged = cur.merge(prev, on="metric_id", how="outer", suffixes=("_당월", "_전월"))

    rows = []
    for _, r in merged.iterrows():
        지표명 = r["지표명_당월"] if pd.notna(r.get("지표명_당월")) else r.get("지표명_전월")
        유형 = r["유형_당월"] if pd.notna(r.get("유형_당월")) else r.get("유형_전월")

        cur_value = r.get("value_당월")
        prev_value = r.get("value_전월")

        cur_reason = _missing_reason("당월", cur_value, r.get("status_당월"))
        prev_reason = _missing_reason("전월", prev_value, r.get("status_전월"))

        if cur_reason or prev_reason:
            비교상태 = "비교 불가 — " + "; ".join(x for x in (cur_reason, prev_reason) if x)
            절대변화 = 상대변화율 = 퍼센트포인트변화 = None
        else:
            절대변화 = cur_value - prev_value
            상대변화율 = None if prev_value == 0 else (cur_value - prev_value) / prev_value * 100
            퍼센트포인트변화 = (cur_value - prev_value) * 100 if 유형 == "비율형" else None
            비교상태 = "비교가능"

        rows.append(
            {
                "metric_id": r["metric_id"],
                "지표명": 지표명,
                "유형": 유형,
                "당월": cur_value,
                "전월": prev_value,
                "절대변화": 절대변화,
                "상대변화율": 상대변화율,
                "퍼센트포인트변화": 퍼센트포인트변화,
                "비교상태": 비교상태,
            }
        )

    return pd.DataFrame(rows, columns=_RESULT_COLUMNS)
