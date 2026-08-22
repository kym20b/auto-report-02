"""3단계 — 계산 결과의 기계적 검증.

CLAUDE.md 6절: 이 단계는 **기계적으로 판정 가능한 것만** 한다. 혼입 변수 층화·
역인과 검토·가설 검정처럼 업무 판단이 필요한 검증은 하지 않고, 하지 않았다는
사실을 validate_all()의 반환값에 그대로 남긴다 — 리포트(6단계) 한계 절에
그대로 들어간다.

여기서 하는 5가지는 전부 "저장된 숫자를 다른 저장된 숫자·규칙과 대조"하는
것뿐이다. 어느 쪽이 맞는지 사람이 판단해야 하는 검증(왜 변했는지, 그 변화가
좋은지 나쁜지)은 하지 않는다.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402

_METRIC_REF_RE = re.compile(r"\[\[([^\]|#]+)")

_RESULT_COLUMNS = ["검증명", "대상지표", "판정", "상세", "값"]


def _empty_df() -> pd.DataFrame:
    return pd.DataFrame(columns=_RESULT_COLUMNS)


def _rows_to_df(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=_RESULT_COLUMNS) if rows else _empty_df()


def _extract_ref(text) -> str | None:
    m = _METRIC_REF_RE.search(str(text))
    return m.group(1).strip() if m else None


# ── 검증 1: 유효구간 ──────────────────────────────────────────

def check_valid_range(metrics_df: pd.DataFrame, catalog: dict, override: bool) -> pd.DataFrame:
    """status가 "유효구간 밖"이면 차단, "구간확장"이면 경고로 남긴다.

    "유효구간 밖"은 승인 없이 계산 자체를 안 한 상태이므로(pipeline/calculate.py),
    이 값이 metrics_df에 남아 있다는 건 리포트에 넣으면 안 되는 값이 섞여 있다는
    뜻이라 차단한다. "구간확장"은 사용자가 게이트에서 명시적으로 승인한 결과이지만,
    그래도 위키 정의서의 유효구간 밖에서 나온 값이라는 사실은 매번 다시 표시해야
    한다(CLAUDE.md 9절: 승인이 한 번 영구 적용되지 않는다) — 그래서 통과가 아니라
    경고로 남긴다. override 인자는 이 사실(전체 실행이 확장 승인 상태였는지)을
    상세 문구에 반영하는 데만 쓴다 — 판정 자체는 지표별 status로 이미 결정돼 있다.
    """
    rows = []
    for _, r in metrics_df.iterrows():
        status = r.get("status")
        if status == "유효구간 밖":
            판정 = "차단"
            상세 = "유효구간 밖 — 승인 없이는 계산되지 않는 값이 결과에 남아 있음"
        elif status == "구간확장":
            valid_range = (catalog.get(r["metric_id"], {}) or {}).get("유효구간", "알 수 없음")
            승인문구 = "이번 실행에서 확장 승인됨" if override else "확장 승인 기록 확인 필요"
            상세 = f"위키 정의서 유효구간({valid_range})을 벗어나 계산됨 — {승인문구}"
            판정 = "경고"
        else:
            판정 = "통과"
            상세 = "유효구간 안"

        rows.append(
            {
                "검증명": "유효구간",
                "대상지표": r["metric_id"],
                "판정": 판정,
                "상세": 상세,
                "값": r.get("value"),
            }
        )

    return _rows_to_df(rows)


# ── 검증 2: 최소표본 ──────────────────────────────────────────

def check_min_sample(metrics_df: pd.DataFrame) -> pd.DataFrame:
    """sample_size < min_sample이면 경고. min_sample이 없는 지표는 애초에 검사
    대상이 아니므로 결과 목록에 아예 넣지 않는다(억지로 "통과"를 채우지 않는다).
    """
    rows = []
    for _, r in metrics_df.iterrows():
        min_sample = r.get("min_sample")
        if pd.isna(min_sample):
            continue

        sample_size = r.get("sample_size")
        if pd.isna(sample_size):
            판정 = "경고"
            상세 = f"표본 크기를 확인할 수 없음 (최소표본 {min_sample:.0f})"
        elif sample_size < min_sample:
            판정 = "경고"
            상세 = f"표본 {sample_size:.0f}건 < 최소표본 {min_sample:.0f}건 — 결론 근거로 쓰지 않음을 명시할 것"
        else:
            판정 = "통과"
            상세 = f"표본 {sample_size:.0f}건 ≥ 최소표본 {min_sample:.0f}건"

        rows.append(
            {
                "검증명": "최소표본",
                "대상지표": r["metric_id"],
                "판정": 판정,
                "상세": 상세,
                "값": r.get("value"),
            }
        )

    return _rows_to_df(rows)


# ── 검증 3: 파생지표 정합성 ──────────────────────────────────────

def check_derived_consistency(metrics_df: pd.DataFrame, catalog: dict) -> pd.DataFrame:
    """"분자/분모가 다른 지표를 참조하는" 파생형(예: arpu, cac_by_channel,
    monthly_churn_rate)만 검사 대상이다. 기준지표+시차 구조(mrr_growth_rate 등)는
    "재조합해서 대조"할 분자·분모 쌍이 없으므로 대상이 아니다.

    분자·분모 지표를 metrics_df에서 같은 month로 찾아 나눈 값을, 저장된 값과
    상대오차 0.01% 이내로 비교한다. 이 오차 허용은 부동소수점 계산 차이만
    흡수하려는 것이지, 로직이 다른데 우연히 비슷한 값을 통과시키려는 게 아니다.
    """
    values_by_id: dict[str, pd.Series] = {mid: g.iloc[0] for mid, g in metrics_df.groupby("metric_id")}

    rows = []
    for _, r in metrics_df.iterrows():
        metric_id = r["metric_id"]
        entry = catalog.get(metric_id, {})
        계산 = entry.get("계산") or {}
        분자, 분모 = 계산.get("분자"), 계산.get("분모")

        if not (isinstance(분자, str) and isinstance(분모, str)):
            continue  # 이 구조가 아닌 지표는 검사 대상 아님

        num_id, den_id = _extract_ref(분자), _extract_ref(분모)
        num_row = values_by_id.get(num_id)
        den_row = values_by_id.get(den_id)
        stored = r.get("value")

        if num_row is None or den_row is None or pd.isna(num_row.get("value")) or pd.isna(den_row.get("value")):
            rows.append(
                {
                    "검증명": "파생지표 정합성",
                    "대상지표": metric_id,
                    "판정": "경고",
                    "상세": f"의존 지표({num_id}/{den_id})가 계산되지 않아 검사 불가",
                    "값": stored,
                }
            )
            continue

        num_val, den_val = num_row["value"], den_row["value"]

        if pd.isna(stored):
            rows.append(
                {
                    "검증명": "파생지표 정합성",
                    "대상지표": metric_id,
                    "판정": "경고",
                    "상세": "저장된 값이 없어 검사 불가",
                    "값": stored,
                }
            )
            continue

        recomputed = None if den_val == 0 else num_val / den_val

        if recomputed is None:
            판정 = "통과" if stored == 0 else "차단"
            상세 = "분모가 0 — 재계산 불가" + ("(저장값도 0으로 일관됨)" if stored == 0 else f"(저장값 {stored}과 불일치)")
        else:
            rel_error = abs(recomputed - stored) / abs(stored) if stored != 0 else abs(recomputed - stored)
            if rel_error <= 0.0001:
                판정 = "통과"
                상세 = f"재계산값 {recomputed:.6g} ≈ 저장값 {stored:.6g} (상대오차 {rel_error:.4%})"
            else:
                판정 = "차단"
                상세 = f"재계산값 {recomputed:.6g} ≠ 저장값 {stored:.6g} (상대오차 {rel_error:.4%})"

        rows.append(
            {
                "검증명": "파생지표 정합성",
                "대상지표": metric_id,
                "판정": 판정,
                "상세": 상세,
                "값": stored,
            }
        )

    return _rows_to_df(rows)


# ── 검증 4: 전월 대비 이상 변동 ─────────────────────────────────

def _mom_threshold(catalog: dict, metric_id: str, default_threshold: float) -> tuple[float, str]:
    """지표별 임계값을 결정한다. 위키 정의서(metrics_catalog.json)의 "변동임계값"
    필드가 있으면 그 값을, 없으면 config.MOM_THRESHOLD(기본값)를 쓴다.

    지표마다 "정상적인 변동 폭"이 다르므로 하나의 전역 임계값으로는 계절성이
    큰 지표(과다 경고)와 안정적인 지표(과소 경고)를 동시에 잘 잡을 수 없다.
    다만 이 값은 위키에서만 정의한다(CLAUDE.md 3절: 정의를 앱 코드에 쓰지
    않는다) — 여기서는 그 필드를 읽어 쓸 뿐, 지표별 숫자를 하드코딩하지 않는다.

    반환하는 두 번째 값(출처)은 화면·리포트에 "이 임계값이 정의서에서 온
    것인지, 기본값을 그냥 쓴 것인지"를 구분해 보여주기 위한 것이다 —
    조용히 기본값을 쓰고 정의서 값인 척하면 안 된다.
    """
    entry_threshold = (catalog.get(metric_id, {}) or {}).get("변동임계값")
    if isinstance(entry_threshold, (int, float)) and not isinstance(entry_threshold, bool):
        return float(entry_threshold), "정의서 값"
    return default_threshold, "기본값"


def check_month_over_month(comparison_df: pd.DataFrame, catalog: dict, default_threshold: float | None = None) -> pd.DataFrame:
    """상대변화율 절대값이 지표별 임계값(%) 이상이면 경고.

    임계값은 지표마다 다를 수 있다 — _mom_threshold()가 위키 정의서의
    "변동임계값" 필드를 우선하고, 없으면 default_threshold(기본 config.MOM_THRESHOLD)로
    떨어진다. 어느 쪽을 썼는지는 상세 문구에 항상 남긴다.

    "비교 불가"는 이상 변동 여부를 판단할 값 자체가 없으므로 경고가 아니라
    정보로만 남긴다(판정은 "통과"로 두되, 상세에 이상 변동 판정 대상이
    아니었음을 명시한다) — CLAUDE.md 9절: 판단 근거 없는 상태를 문제 있는
    상태처럼 표시하지 않는다.
    """
    if default_threshold is None:
        default_threshold = config.MOM_THRESHOLD

    rows = []
    for _, r in comparison_df.iterrows():
        metric_id = r["metric_id"]
        비교상태 = str(r.get("비교상태", ""))
        rate = r.get("상대변화율")
        threshold, 출처 = _mom_threshold(catalog, metric_id, default_threshold)

        if 비교상태.startswith("비교 불가"):
            판정 = "통과"
            reason = 비교상태.split("—", 1)[-1].strip()
            상세 = f"비교 불가({reason}) — 이상 변동 판정 대상 아님(정보)"
        elif pd.isna(rate):
            판정 = "통과"
            상세 = "상대변화율을 계산할 수 없음(전월이 0) — 이상 변동 판정 대상 아님(정보)"
        elif abs(rate) >= threshold:
            판정 = "경고"
            상세 = f"전월 대비 {rate:+.1f}% 변동 (임계값 ±{threshold:g}%, {출처})"
        else:
            판정 = "통과"
            상세 = f"전월 대비 {rate:+.1f}% 변동 (임계값 ±{threshold:g}% 이내, {출처})"

        rows.append(
            {
                "검증명": "전월 대비 이상 변동",
                "대상지표": metric_id,
                "판정": 판정,
                "상세": 상세,
                "값": rate,
            }
        )

    return _rows_to_df(rows)


# ── 검증 5: 합계 대조 ───────────────────────────────────────────

def check_totals(metrics_df: pd.DataFrame) -> pd.DataFrame:
    """세그먼트(채널 등)별로 쪼갠 값과 전체 값을 대조한다.

    지금 pipeline/calculate.py는 지표당 값을 하나만 계산한다 — cac_by_channel
    카탈로그에 "그룹핑" 필드가 있어도, 채널별로 나눠 계산하는 로직 자체가 아직
    없다. 그러니 metrics_df에는 애초에 대조할 "세그먼트 합"이 존재하지 않는다.
    억지로 무언가를 비교한 척하지 않고 "해당 없음"으로 통과 반환한다 —
    calculate.py가 세그먼트별 계산을 지원하게 되어 metrics_df에 세그먼트를
    구분하는 컬럼이 생기면, 그때 이 함수가 실제 대조 로직을 갖게 된다.
    """
    if "세그먼트" not in metrics_df.columns:
        return _rows_to_df(
            [
                {
                    "검증명": "합계 대조",
                    "대상지표": None,
                    "판정": "통과",
                    "상세": "세그먼트 단위로 계산된 지표가 없어 해당 없음 (calculate.py는 지표당 값을 하나만 계산함)",
                    "값": None,
                }
            ]
        )

    # 세그먼트 컬럼이 생긴 이후를 위한 자리 — 지금은 위 분기에서 항상 반환된다.
    rows = []
    for metric_id, group in metrics_df.groupby("metric_id"):
        총계_row = group[group["세그먼트"].isna()]
        세그먼트_rows = group[group["세그먼트"].notna()]
        if 총계_row.empty or 세그먼트_rows.empty:
            continue
        총계 = 총계_row.iloc[0]["value"]
        세그먼트합 = 세그먼트_rows["value"].sum()
        rel_error = abs(세그먼트합 - 총계) / abs(총계) if 총계 else abs(세그먼트합 - 총계)
        판정 = "통과" if rel_error <= 0.0001 else "차단"
        rows.append(
            {
                "검증명": "합계 대조",
                "대상지표": metric_id,
                "판정": 판정,
                "상세": f"세그먼트 합 {세그먼트합:.6g} vs 전체 {총계:.6g} (상대오차 {rel_error:.4%})",
                "값": 총계,
            }
        )

    return _rows_to_df(rows)


# ── 요약 ───────────────────────────────────────────────────────

_자동검증하지_않은_것 = ["혼입 변수 층화", "역인과 검토", "가설 검정"]


def validate_all(
    metrics_df: pd.DataFrame,
    comparison_df: pd.DataFrame,
    catalog: dict,
    override: bool,
    threshold: float | None = None,
) -> dict:
    """5종 검증을 전부 실행하고 하나로 합친다.

    전체판정은 항목별 판정 중 가장 심각한 것을 따른다: 차단이 하나라도 있으면
    "차단", 없고 경고가 있으면 "경고", 둘 다 없으면 "통과". 이 순서를 반대로
    하면(예: 경고를 우선) 실제로는 차단된 값이 섞여 있는데 전체가 "경고"로만
    보여서 실제보다 약한 신호를 준다.

    "자동검증하지_않은_것"은 항상 고정된 3개 목록을 돌려준다 — 이번 실행에
    우연히 해당 사항이 없었다고 목록에서 빼면 안 된다. CLAUDE.md 6절: "하지
    않았다는 사실"은 결과와 무관하게 항상 리포트에 명시돼야 한다.
    """
    results = pd.concat(
        [
            check_valid_range(metrics_df, catalog, override),
            check_min_sample(metrics_df),
            check_derived_consistency(metrics_df, catalog),
            check_month_over_month(comparison_df, catalog, threshold),
            check_totals(metrics_df),
        ],
        ignore_index=True,
    )

    차단수 = int((results["판정"] == "차단").sum())
    경고수 = int((results["판정"] == "경고").sum())

    if 차단수 > 0:
        전체판정 = "차단"
    elif 경고수 > 0:
        전체판정 = "경고"
    else:
        전체판정 = "통과"

    return {
        "전체판정": 전체판정,
        "차단수": 차단수,
        "경고수": 경고수,
        "항목별_결과": results.to_dict(orient="records"),
        "자동검증하지_않은_것": list(_자동검증하지_않은_것),
    }
