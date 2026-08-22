"""2단계 — 스테이징 적재 후 지표 계산.

CLAUDE.md 5-2절: 업로드 파일은 매번 교체되는 스테이징 테이블로만 올린다.
INSERT/UPDATE/MERGE 같은 DML은 쓰지 않는다 — BigQuery 샌드박스(결제 계정 없는
프로젝트)에서는 DML이 막히므로, 로드 잡(load job)만으로 끝까지 갈 수 있어야 한다.
계산 로직은 지표별 하드코딩 SQL이 아니라, metrics_catalog의 계산 명세(원천·집계·
조인·조건)로 SQL을 조립하는 방식을 따른다(5주차 calc_metrics.py와 같은 구조).

BigQuery 연결은 MCP가 아니라 이 모듈이 google-cloud-bigquery로 직접 맺는다 —
사람이 대화형으로 승인하지 않아도 끝까지 도는 무인 실행 경로이기 때문이다.
"""

from __future__ import annotations

import calendar
import re
import sys
from datetime import date
from pathlib import Path

import pandas as pd
from google.cloud import bigquery

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from pipeline.profile import extract_source_tables  # noqa: E402


# ── BigQuery 클라이언트 ──────────────────────────────────────────

def get_bq_client() -> bigquery.Client:
    """config.BQ_PROJECT로 연결한다. None이면 ADC(Application Default Credentials)의
    기본 프로젝트를 쓴다 — bigquery.Client(project=None)의 표준 동작 그대로다.
    """
    return bigquery.Client(project=config.BQ_PROJECT)


# ── 함수 1: 스테이징 적재 ─────────────────────────────────────────

def load_staging(df: pd.DataFrame, table_name: str, client: bigquery.Client) -> str:
    """업로드 파일을 staging_{table_name} 테이블로 적재하고 전체 경로를 반환한다.

    load_table_from_dataframe은 내부적으로 로드 잡을 쓴다 — DML(INSERT 등)이 아니라
    BigQuery 샌드박스에서도 동작한다(CLAUDE.md 5-2절). write_disposition=WRITE_TRUNCATE로
    매 실행마다 테이블 내용을 통째로 교체한다: 원본 테이블에 이어붙이지 않고, 스테이징
    테이블 자체가 "이번 업로드 그 자체"만 담게 유지한다.

    적재 후 BigQuery에 실제로 반영된 행수를 조회해 df 행수와 대조한다 — 로드 잡이
    "성공"으로 끝나도 일부 행이 스키마 불일치 등으로 조용히 버려질 수 있어서, 성공
    여부를 잡 상태가 아니라 최종 행수로 재확인한다.
    """
    staging_table_name = f"{config.STAGING_PREFIX}{table_name}"
    table_ref = f"{client.project}.{config.BQ_DATASET}.{staging_table_name}"

    job_config = bigquery.LoadJobConfig(write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE)
    load_job = client.load_table_from_dataframe(df, table_ref, job_config=job_config)
    load_job.result()

    loaded_table = client.get_table(table_ref)
    if loaded_table.num_rows != len(df):
        raise RuntimeError(
            f"적재 행수 불일치: 업로드 파일 {len(df)}행, 스테이징 테이블 {loaded_table.num_rows}행 — "
            "일부 행이 로드 중 누락됐을 수 있습니다."
        )

    return table_ref


# ── 함수 2: SQL 조립 ─────────────────────────────────────────────

def build_sql(metric_spec: dict, dataset: str, staging_map: dict) -> str:
    """계산 스펙(원천·집계·조인·조건)으로 SQL을 조립한다.

    metric_spec은 지표 정의서의 최상위 "계산" 딕셔너리(카운트형/금액형)이거나,
    비율형의 "분자"/"분모" 하위 딕셔너리다 — 둘 다 원천·집계·조인·조건 모양이
    같으므로 이 함수 하나로 둘 다 처리한다.

    원천이 "usage_history + customers"처럼 "+"로 이어져 있으면 각 테이블을 조인한다.
    "조인" 필드 하나로 두 테이블 사이의 ON 조건을 표현하는 게 이 카탈로그의 관례라서
    (실제로 3개 이상을 조인하는 지표는 없음), 3개 이상이 와도 같은 조인 조건을
    반복 적용한다 — 카탈로그에 아직 없는 모양이라 정확성을 보장하지 않는다.

    테이블 별칭은 항상 원래(카탈로그) 테이블명을 쓴다 — 조인/조건 문자열이
    "usage_history.customer_id"처럼 원래 이름으로 컬럼을 한정하기 때문에, 별칭을
    스테이징 이름으로 바꾸면 그 참조가 깨진다. staging_map은 FROM/JOIN 절의
    실제 물리 테이블만 바꾸고, 별칭과 컬럼 참조는 그대로 둔다.

    value(집계식 결과)와 sample_size(COUNT(*))를 항상 같이 뽑는다. 집계식이 이미
    COUNT류인지 SUM/AVG인지 문자열로 판별하려 들지 않기 위해서다 — 최소표본 비교는
    호출부에서 sample_size만 보면 된다.

    @month/@month_start/@month_end는 여기서 값으로 치환하지 않는다. 이 자리표시자는
    이미 BigQuery의 네임드 쿼리 파라미터 문법 그대로이므로, 실행할 때
    QueryJobConfig(query_parameters=...)로 바인딩한다(문자열 치환보다 안전하고,
    카탈로그 원문을 그대로 유지할 수 있다).
    """
    원천 = metric_spec.get("원천")
    집계 = metric_spec.get("집계")
    조인 = metric_spec.get("조인")
    조건 = metric_spec.get("조건")

    if not 원천 or not 집계:
        raise ValueError(f"계산 스펙에 원천/집계가 없습니다: {metric_spec}")

    table_names = [t.strip() for t in str(원천).split("+") if t.strip()]

    def resolved(name: str) -> str:
        physical = staging_map.get(name, name)
        return f"`{dataset}.{physical}`"

    from_clause = f"{resolved(table_names[0])} AS {table_names[0]}"
    join_clauses = [f"JOIN {resolved(t)} AS {t} ON {조인}" for t in table_names[1:]]

    # SUM은 매칭되는 행이 0개면 SQL 표준상 NULL을 돌려준다(COUNT는 0을 돌려주지만 SUM은 아니다).
    # 하지만 "이탈자가 0명이라 손실액이 0원"은 진짜 값이 0인 경우이지 "데이터 없음"이 아니다
    # (CLAUDE.md 9절이 금지하는 건 유효구간 밖·표본부족을 0으로 둔갑시키는 것이지, 빈 집합의
    # 합계를 0으로 두는 것이 아니다) — 그래서 SUM만 COALESCE(..., 0)으로 감싼다. AVG는 그대로
    # NULL로 둔다: 0으로 나눈 평균은 실제로 "정의되지 않음"이 맞기 때문이다.
    집계_sql = re.sub(r"(?i)^\s*sum\((.*)\)\s*$", r"COALESCE(SUM(\1), 0)", str(집계).strip())

    lines = [f"SELECT {집계_sql} AS value, COUNT(*) AS sample_size", f"FROM {from_clause}"]
    lines.extend(join_clauses)
    if 조건:
        lines.append(f"WHERE {조건}")

    return "\n".join(lines)


def _query_params(month: str) -> list[bigquery.ScalarQueryParameter]:
    year, mon = (int(p) for p in month.split("-"))
    month_start = date(year, mon, 1)
    month_end = date(year, mon, calendar.monthrange(year, mon)[1])
    return [
        bigquery.ScalarQueryParameter("month", "STRING", month),
        bigquery.ScalarQueryParameter("month_start", "DATE", month_start),
        bigquery.ScalarQueryParameter("month_end", "DATE", month_end),
    ]


def _run_scalar_query(client: bigquery.Client, sql: str, month: str) -> tuple[float | int | None, int]:
    job_config = bigquery.QueryJobConfig(query_parameters=_query_params(month))
    rows = list(client.query(sql, job_config=job_config).result())
    row = rows[0]
    return row["value"], row["sample_size"]


# ── 함수 3: 지표 계산 ─────────────────────────────────────────────

_METRIC_REF_RE = re.compile(r"\[\[([^\]|#]+)")
_RESULT_COLUMNS = ["metric_id", "지표명", "유형", "month", "value", "sample_size", "min_sample", "status", "원천", "부분갱신"]


def _extract_ref(text: str) -> str | None:
    m = _METRIC_REF_RE.search(str(text))
    return m.group(1).strip() if m else None


def _parse_range(range_str: str | None) -> tuple[str, str] | None:
    if not range_str:
        return None
    parts = str(range_str).split("~")
    if len(parts) != 2:
        return None
    start, end = parts[0].strip(), parts[1].strip()
    return (start, end) if start and end else None


def _min_sample(entry: dict) -> int | None:
    raw = entry.get("최소표본")
    return int(raw) if isinstance(raw, (int, float)) else None


def month_range(start: str, end: str) -> list[str]:
    sy, sm = (int(p) for p in start.split("-"))
    ey, em = (int(p) for p in end.split("-"))
    months = []
    y, m = sy, sm
    while (y, m) <= (ey, em):
        months.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return months


def shift_month(month: str, delta: int) -> str:
    y, m = (int(p) for p in month.split("-"))
    total = y * 12 + (m - 1) + delta
    y2, m2 = divmod(total, 12)
    return f"{y2:04d}-{m2 + 1:02d}"


def _effective_staging_map(month: str, upload_period: tuple[str, str] | None, staging_map: dict) -> dict:
    """스테이징 치환은 "이번에 올라온 기간"에만 적용한다.

    스테이징 테이블은 이번 업로드 하나로 WRITE_TRUNCATE되므로 그 달의 행만 들어있다.
    변화율형처럼 몇 달 전 값을 다시 계산해야 하는 경우, 그 과거 달은 스테이징에
    없으므로 원본(비스테이징) 테이블을 그대로 써야 한다 — 안 그러면 스테이징 테이블을
    조회했는데 해당 월 행이 없어 결과가 조용히 비어버린다.
    """
    if upload_period and upload_period[0] <= month <= upload_period[1]:
        return staging_map
    return {}


def _error_row(metric_id: str, 지표명: str, 유형: str, month: str, 원천: str, 부분갱신: bool) -> dict:
    return {
        "metric_id": metric_id,
        "지표명": 지표명,
        "유형": 유형,
        "month": month,
        "value": None,
        "sample_size": None,
        "min_sample": None,
        "status": "계산오류",
        "원천": 원천,
        "부분갱신": 부분갱신,
    }


def _compute_value(
    계산: dict,
    month: str,
    lookup: dict,
    upload_period: tuple[str, str] | None,
    staging_map: dict,
    client: bigquery.Client,
    override: bool,
    cache: dict,
    sql_log: dict | None,
    queries_out: list[str],
) -> tuple[float | int | None, int | None]:
    """계산 구조 4가지 모양에 따라 (value, sample_size)를 구한다.

    - 기초형(계산.원천이 문자열): build_sql로 바로 조회.
    - 비율형(계산.분자/분모가 하위 계산 딕셔너리): 분자·분모를 각각 조회해 나눈다.
      sample_size는 분모의 sample_size(그 지표가 기반한 모집단 크기)를 쓴다.
    - 파생형(계산.분자/분모가 [[metric_id]] 참조 문자열): 참조된 지표를 재귀로
      먼저 계산(_calculate_one, 캐시됨)한 뒤 나눈다.
    - 변화율형(계산.기준지표 + 계산.시차): 기준지표를 당월과 (당월+시차)월 두 번
      계산해 증감률을 낸다.

    queries_out은 이 호출이 직접 실행한 SQL을 순서대로 담는 리스트다(호출자인
    _calculate_one이 채워서 넘긴다). 파생형·변화율형은 자기 자신의 쿼리가
    없다 — 재귀로 부르는 _calculate_one들이 sql_log에 각자의 (metric_id, month)
    키로 이미 기록하므로, 여기서 다시 채울 게 없다.
    """
    if isinstance(계산.get("원천"), str):
        eff_map = _effective_staging_map(month, upload_period, staging_map)
        sql = build_sql(계산, config.BQ_DATASET, eff_map)
        queries_out.append(sql)
        return _run_scalar_query(client, sql, month)

    분자, 분모 = 계산.get("분자"), 계산.get("분모")

    if isinstance(분자, dict) and isinstance(분모, dict):
        eff_map = _effective_staging_map(month, upload_period, staging_map)
        num_sql = build_sql(분자, config.BQ_DATASET, eff_map)
        den_sql = build_sql(분모, config.BQ_DATASET, eff_map)
        queries_out.append(num_sql)
        queries_out.append(den_sql)
        num_val, _ = _run_scalar_query(client, num_sql, month)
        den_val, den_sample = _run_scalar_query(client, den_sql, month)
        if not den_val:
            raise ValueError("분모가 0이거나 없어 비율을 계산할 수 없음")
        return num_val / den_val, den_sample

    if isinstance(분자, str) and isinstance(분모, str):
        num_id, den_id = _extract_ref(분자), _extract_ref(분모)
        num = _calculate_one(num_id, month, lookup, upload_period, staging_map, client, override, cache, sql_log)
        den = _calculate_one(den_id, month, lookup, upload_period, staging_map, client, override, cache, sql_log)
        if num["status"] in ("계산오류", "유효구간 밖") or den["status"] in ("계산오류", "유효구간 밖"):
            raise RuntimeError(f"의존 지표 상태 이상 — {num_id}: {num['status']}, {den_id}: {den['status']}")
        if not den["value"]:
            raise ValueError(f"분모 지표 '{den_id}'의 값이 0이거나 없어 비율을 계산할 수 없음")
        return num["value"] / den["value"], den["value"]

    기준지표, 시차 = 계산.get("기준지표"), 계산.get("시차")
    if isinstance(기준지표, str) and 시차 is not None:
        base_id = _extract_ref(기준지표)
        lag_month = shift_month(month, int(시차))
        current = _calculate_one(base_id, month, lookup, upload_period, staging_map, client, override, cache, sql_log)
        previous = _calculate_one(
            base_id, lag_month, lookup, upload_period, staging_map, client, override, cache, sql_log
        )
        if current["status"] in ("계산오류", "유효구간 밖") or previous["status"] in ("계산오류", "유효구간 밖"):
            raise RuntimeError(
                f"기준 지표 상태 이상 — {base_id}@{month}: {current['status']}, {base_id}@{lag_month}: {previous['status']}"
            )
        if not previous["value"]:
            raise ValueError(f"기준 지표 '{base_id}'의 {lag_month} 값이 0이거나 없어 변화율을 계산할 수 없음")
        value = (current["value"] - previous["value"]) / previous["value"]
        return value, current["sample_size"]

    raise ValueError(f"알 수 없는 계산 구조입니다: {계산}")


def _calculate_one(
    metric_id: str,
    month: str,
    lookup: dict,
    upload_period: tuple[str, str] | None,
    staging_map: dict,
    client: bigquery.Client,
    override: bool,
    cache: dict,
    sql_log: dict | None = None,
) -> dict:
    """지표 하나·월 하나를 계산한다. (metric_id, month) 단위로 캐시한다 —

    같은 기초 지표가 여러 파생 지표의 분모로 반복 등장하거나(예: active_customers_contract가
    arpu와 monthly_churn_rate 양쪽에서 쓰임), 변화율형이 같은 지표를 당월·전월 두 번
    조회하는 식으로 같은 (지표, 월) 조합이 여러 번 필요해지기 때문이다.

    sql_log를 넘기면(dict), 이 호출이 직접 실행한 SQL을 sql_log[(metric_id, month)]에
    남긴다 — app.py가 "실행된 SQL 쿼리 보기"에 그대로 쓴다. 파생형·변화율형처럼
    자기 쿼리가 없는 지표는 이 키에 아무것도 안 남는다(재귀로 부른 하위 지표의
    키에 각자 남는다) — 실제로 실행되지 않은 쿼리를 지어내 보여주지 않기 위해서다.
    """
    key = (metric_id, month)
    if key in cache:
        return cache[key]

    entry = lookup.get(metric_id)
    if entry is None:
        # metrics_to_run에 의존 지표가 빠져 있는 경우 — calculate()의 docstring 참고.
        result = _error_row(metric_id, metric_id, "?", month, "", False)
        cache[key] = result
        return result

    지표명 = entry.get("지표명", metric_id)
    유형 = entry.get("유형", "")
    계산 = entry.get("계산") or {}
    sources = extract_source_tables(entry, lookup)
    원천_str = ", ".join(sorted(sources))
    부분갱신 = len(sources) > 1
    min_sample = _min_sample(entry)

    valid_range = _parse_range(entry.get("유효구간"))
    out_of_range = valid_range is not None and not (valid_range[0] <= month <= valid_range[1])

    if out_of_range and not override:
        result = {
            "metric_id": metric_id,
            "지표명": 지표명,
            "유형": 유형,
            "month": month,
            "value": None,
            "sample_size": None,
            "min_sample": min_sample,
            "status": "유효구간 밖",
            "원천": 원천_str,
            "부분갱신": 부분갱신,
        }
        cache[key] = result
        return result

    queries: list[str] = []
    try:
        value, sample_size = _compute_value(
            계산, month, lookup, upload_period, staging_map, client, override, cache, sql_log, queries
        )
    except Exception:
        result = _error_row(metric_id, 지표명, 유형, month, 원천_str, 부분갱신)
        if sql_log is not None and queries:
            sql_log[key] = queries
        cache[key] = result
        return result

    if sql_log is not None and queries:
        sql_log[key] = queries

    if min_sample is not None and sample_size is not None and sample_size < min_sample:
        status = "표본부족"
    elif out_of_range:
        status = "구간확장"
    else:
        status = "OK"

    result = {
        "metric_id": metric_id,
        "지표명": 지표명,
        "유형": 유형,
        "month": month,
        "value": value,
        "sample_size": sample_size,
        "min_sample": min_sample,
        "status": status,
        "원천": 원천_str,
        "부분갱신": 부분갱신,
    }
    cache[key] = result
    return result


def calculate(
    metrics_to_run: list[dict],
    period: tuple[str, str],
    staging_map: dict,
    client: bigquery.Client,
    override: bool,
    sql_log: dict | None = None,
    cache: dict | None = None,
) -> pd.DataFrame:
    """metrics_to_run에 담긴 지표들을 period의 각 달에 대해 계산한다.

    cache를 넘기면(dict) 그 안에 (metric_id, month) 결과를 쌓아가며 재사용한다 —
    넘기지 않으면(기본값 None) 이 호출 안에서만 쓰고 버릴 새 dict를 만든다.
    pipeline/charts.py의 build_trend()처럼 이 함수를 여러 달에 걸쳐 반복 호출해야
    할 때, 같은 dict를 계속 넘기면 이전 호출에서 이미 계산한 (metric_id, month)를
    다시 쿼리하지 않는다(예: 변화율형이 필요로 하는 전월 값이 바로 그 전월 반복에서
    이미 계산됐을 수 있다).

    sql_log에 dict를 넘기면 실행 도중 채워진다 — 키는 (metric_id, month), 값은
    그 계산이 실제로 실행한 SQL 문자열 리스트다. 화면에 "실제로 이 쿼리가
    돌았다"를 보여주기 위한 것이라, 재구성한 SQL이 아니라 매 쿼리 실행 직전에
    그대로 기록한다.

    metrics_to_run은 metric_id를 포함한 지표 정의서 항목(dict)의 리스트다. 여기엔
    "계산 대상"으로 판단된 지표뿐 아니라, 그 지표들이 재귀적으로 의존하는 지표도
    모두 포함해야 한다 — 예를 들어 arpu는 billed_revenue_active와
    active_customers_contract에 의존하는데, active_customers_contract 자체는
    이번 업로드 테이블을 직접 쓰지 않아 "계산 대상"(관련) 목록에는 안 잡히지만
    arpu 계산에는 반드시 필요하다. 가장 안전한 호출법은 metrics_catalog.values()를
    통째로 넘기는 것이다 — 의존 지표가 빠져 있으면 그 지표를 필요로 하는 항목이
    "계산오류"로 표시되고 나머지는 계속 진행된다(크래시하지 않는다).

    override는 이번 실행 전체에 적용되는 단일 스위치다(2단계 승인 게이트에서
    사용자가 체크박스로 승인한 값을 그대로 전달). 유효구간을 벗어난 달을 계산할지
    말지를 지표마다 다르게 취급하지 않는다 — 승인은 "이번 실행 전체"에 대한
    판단이었기 때문이다.

    상태 우선순위: 계산오류 > 유효구간 밖 > 표본부족 > 구간확장 > OK.
    표본부족을 구간확장보다 먼저 보는 이유는, 표본 크기 문제는 override 여부와
    무관하게 이 숫자를 신뢰할 수 있는지에 대한 별개의 경고이기 때문이다.
    """
    lookup = {m["metric_id"]: m for m in metrics_to_run}
    months = month_range(period[0], period[1])
    if cache is None:
        cache = {}

    rows = []
    for entry in metrics_to_run:
        metric_id = entry.get("metric_id")
        for month in months:
            rows.append(
                _calculate_one(metric_id, month, lookup, period, staging_map, client, override, cache, sql_log)
            )

    return pd.DataFrame(rows, columns=_RESULT_COLUMNS)
