"""공통 색상 상수·유틸. DESIGN.md의 Tailwind 500 팔레트와
CLAUDE.md 7절 "상태 색 대응"을 따른다. 이 대응은 화면·리포트·이메일에서 항상 같아야 한다.
"""

COLOR_OK = "#10b981"  # emerald — 통과 / OK
COLOR_WARN = "#f59e0b"  # amber — 경고 / 표본부족
COLOR_BLOCK = "#f43f5e"  # rose — 차단 / 검증 실패
COLOR_NONE = "#64748b"  # slate — 데이터 없음 / 유효구간 밖

# 추이 차트의 계열(시리즈) 색상. emerald/amber/rose/slate는 상태 색으로 예약돼
# 있어서(위) 시리즈 색으로 재사용하지 않는다 — dataviz 스킬의 색상 팔레트
# validate_palette.js로 라이트·다크 모드 둘 다 통과를 확인한 조합(blue/pink)이다.
# 차트마다 첫 번째 계열은 항상 CHART_COLOR_A, 두 번째는 항상 CHART_COLOR_B로
# 고정 순서로 쓴다 — 지표가 바뀔 때마다 색을 새로 배정하지 않는다.
CHART_COLOR_A = "#3b82f6"  # blue-500
CHART_COLOR_B = "#ec4899"  # pink-500

# CLAUDE.md 7절 상태 3종 + 진행 단계 상태(완료/진행중/대기)를 같은 색 체계로 매핑한다.
# 완료↔통과, 진행중↔경고(지금 주의가 필요한 지점), 대기↔데이터없음(아직 판단 근거가 없는 상태)로
# 자연스럽게 대응되므로 두 용도에 같은 함수를 재사용한다.
_STATUS_COLOR_MAP = {
    "통과": COLOR_OK,
    "OK": COLOR_OK,
    "완료": COLOR_OK,
    "경고": COLOR_WARN,
    "표본부족": COLOR_WARN,
    "진행중": COLOR_WARN,
    "차단": COLOR_BLOCK,
    "검증실패": COLOR_BLOCK,
    "검증 실패": COLOR_BLOCK,
    "데이터없음": COLOR_NONE,
    "데이터 없음": COLOR_NONE,
    "유효구간밖": COLOR_NONE,
    "유효구간 밖": COLOR_NONE,
    "대기": COLOR_NONE,
    "준비됨": COLOR_WARN,
}


def status_color(status: str) -> str:
    """상태 문자열에 대응하는 색상 코드를 반환한다. 매핑에 없으면 slate(데이터없음)로 처리한다."""
    return _STATUS_COLOR_MAP.get(status, COLOR_NONE)


def status_badge(label: str, status: str) -> str:
    """상태 배지 HTML을 반환한다. st.markdown(..., unsafe_allow_html=True)로 렌더링한다."""
    color = status_color(status)
    return (
        '<span style="display:inline-block;padding:2px 10px;border-radius:999px;'
        f"font-size:0.85em;font-weight:600;color:{color};background-color:{color}22;"
        f'border:1px solid {color};">{label}</span>'
    )


# ── 숫자 서식 ─────────────────────────────────────────────────
#
# 지표 값을 화면에 보여줄 때 쓰는 공통 포맷터. 2·3·4단계가 전부 같은 함수를
# 쓴다 — 표에서는 "27,265,712원"으로, 카드에서는 "27.8백만원"으로 서로 다르게
# 보여줘야 할 때가 있어서 abbreviate를 옵션으로 뒀지, 두 군데가 다른 규칙을
# 쓰는 건 아니다.


def _is_missing(value) -> bool:
    if value is None:
        return True
    try:
        return bool(value != value)  # NaN은 자기 자신과도 다르다(math.isnan 없이도 동작)
    except TypeError:
        return False


def format_money(value, abbreviate: bool = False) -> str:
    """천단위 콤마 + "원". abbreviate=True이고 백만 이상이면 "27.8백만원"으로 축약한다."""
    if _is_missing(value):
        return "-"
    if abbreviate and abs(value) >= 1_000_000:
        return f"{value / 1_000_000:,.1f}백만원"
    return f"{value:,.0f}원"


def format_percent(value) -> str:
    """0~1 사이 비율값을 소수점 1자리 %로. 예: 0.32 → "32.0%"."""
    if _is_missing(value):
        return "-"
    return f"{value * 100:.1f}%"


def format_count(value, unit: str = "명") -> str:
    """콤마 + 단위. 예: 482, "명" → "482명"."""
    if _is_missing(value):
        return "-"
    return f"{value:,.0f}{unit}"


def format_quantity(value, unit: str) -> str:
    """소수점 1자리 + 단위. 위키 정의서의 "단위" 필드가 있는 수량형 지표(예: GB)에 쓴다."""
    if _is_missing(value):
        return "-"
    return f"{value:,.1f}{unit}"


# ── 지표 값 표시 종류 판별 ────────────────────────────────────────
#
# app.py(2~4단계 화면)와 pipeline/report.py(6단계 마크다운 리포트)가 지표 값을
# "금액/비율/카운트/숫자" 중 무엇으로 보여줄지 판단하는 로직을 공유한다 —
# 원래 app.py에만 있던 걸 여기로 옮겼다(CLAUDE.md 7절: 화면과 문서의 시각
# 언어가 어긋나면 안 된다. 로직이 두 군데에 따로 있으면 반드시 갈라진다).

import re as _re

METRIC_REF_RE = _re.compile(r"\[\[([^\]|#]+)")


def extract_ref(text) -> str | None:
    """"[[metric_id]]" 또는 "[[metric_id]] — 설명" 형태 문자열에서 metric_id만 뽑는다."""
    m = METRIC_REF_RE.search(str(text))
    return m.group(1).strip() if m else None


def display_kind(entry: dict, metrics_catalog: dict) -> str:
    """이 지표의 값을 어떤 단위로 보여줄지 판별한다 — "금액"/"비율"/"카운트"/"숫자".

    유형 필드가 직접 알려주면 그대로 쓴다. "파생형"은 유형만으로 원/%를 구분할 수
    없다 — 예를 들어 arpu(금액형 나누기 카운트형 = 원)와 monthly_churn_rate(카운트형
    나누기 카운트형 = %)가 둘 다 "파생형"이다. 그래서 계산 구조를 본다: 기준지표+시차
    조합(변화율형, 예: mrr_growth_rate)은 두 시점 값의 증감률이므로 항상 %다.
    분자·분모가 둘 다 카운트형 지표를 참조하면 명/명이라 %, 분자가 금액형이고
    분모가 카운트형이면 "OO당 금액"이라 원 단위로 보여준다(지표명에 이미 "~당"이
    담겨 있어 원으로만 표시해도 자연스럽다).
    """
    유형 = entry.get("유형", "")
    if "금액" in 유형:
        return "금액"
    if "비율" in 유형:
        return "비율"
    if "카운트" in 유형:
        return "카운트"

    계산 = entry.get("계산") or {}
    if "기준지표" in 계산:
        return "비율"

    분자, 분모 = 계산.get("분자"), 계산.get("분모")
    if isinstance(분자, str) and isinstance(분모, str):
        num_type = (metrics_catalog.get(extract_ref(분자)) or {}).get("유형", "")
        den_type = (metrics_catalog.get(extract_ref(분모)) or {}).get("유형", "")
        if "카운트" in num_type and "카운트" in den_type:
            return "비율"
        if "금액" in num_type and "카운트" in den_type:
            return "금액"

    return "숫자"


def format_metric_value(entry: dict, value, metrics_catalog: dict, abbreviate: bool = False) -> str:
    """이 지표를 어떤 단위로 보여줄지는 display_kind가 판단하고, 실제 문자열
    포맷팅(콤마·소수점자리·단위 붙이기)은 이 파일의 format_* 함수에 맡긴다 —
    화면(2~4단계)과 리포트(6단계)가 전부 같은 함수를 쓴다.
    """
    if _is_missing(value):
        return "-"

    # 위키 정의서에 "단위"가 명시돼 있으면 그걸 최우선으로 쓴다(예: avg_data_usage의 "GB").
    # 유형 문자열 패턴 매칭보다 명시적 단위가 더 신뢰할 수 있는 신호이고, 이렇게 하면
    # 새 지표가 "단위"를 달고 오더라도 이 코드를 다시 건드릴 필요가 없다 — 지표별
    # 하드코딩 없이 위키 쪽 변경만으로 서식이 따라온다(CLAUDE.md 9절).
    단위 = entry.get("단위")
    if 단위:
        return format_quantity(value, 단위)

    kind = display_kind(entry, metrics_catalog)
    if kind == "금액":
        return format_money(value, abbreviate=abbreviate)
    if kind == "비율":
        return format_percent(value)
    if kind == "카운트":
        return format_count(value)
    return f"{value:,.2f}"


def format_rate_change(value) -> str | None:
    """이미 %로 표현된 변화율(예: compare.py의 상대변화율)을 부호 포함 문자열로.
    예: -7.2 → "-7.2%". 값이 없으면 None을 돌려준다(빈 문자열이 아니라) —
    st.metric(delta=...)에 그대로 넘기면 delta 자체가 표시 안 되게 하기 위해서다.
    """
    if _is_missing(value):
        return None
    return f"{value:+.1f}%"
