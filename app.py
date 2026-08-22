"""Streamlit 진입점. CLAUDE.md 2절의 8단계 흐름과 승인 게이트를 담당한다.

지금은 1~6단계(데이터 투입 → 지표 계산 → 검증 → 대시보드 → 내용·검증 결과
확인 게이트 → 리포트 생성)까지 구현한다. 7~8단계는 자리만 잡아둔다 — 단계를
건너뛸 수 없다는 원칙(CLAUDE.md 9절)에 따라, 실제 로직이 없는 상태에서 결과를
흉내 내지 않는다.
"""

import html
import json
from datetime import datetime
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from google.api_core.exceptions import Forbidden, PermissionDenied, Unauthenticated, Unauthorized
from google.auth.exceptions import DefaultCredentialsError, RefreshError

import common
import config
from pipeline import calculate, charts, compare, email_draft, manual_sections, profile, report, validate

# BigQuery 연결·조회 과정에서 이 예외들이 나오면 "인증 실패"로 분류해 gcloud 안내를 보여준다.
# 그 외 예외는 일반 오류로 취급한다(원인이 인증이 아닐 수 있으므로 엉뚱한 해결책을 주지 않는다).
_AUTH_ERRORS = (DefaultCredentialsError, RefreshError, Forbidden, PermissionDenied, Unauthenticated, Unauthorized)

STEPS = [
    (1, "데이터 파일 투입"),
    (2, "스키마 점검 → 지표 계산"),
    (3, "검증 실행"),
    (4, "대시보드 렌더링"),
    (5, "내용·검증 결과 확인"),
    (6, "리포트 생성"),
    (7, "이메일 초안 생성"),
    (8, "발송 확정"),
]

st.set_page_config(page_title="월간 리포트 자동화- 강사2", layout="wide")

# 5단계 확인 체크리스트. key는 위젯 키이자 run_log.json "확인한_체크항목"에 남기는
# 식별자다 — 고정 4항목이다(CLAUDE.md 2절: 승인은 판정이지 내용 입력이 아니다).
_STEP5_CHECKS = [
    ("step5_chk_period", "계산_대상_기간"),
    ("step5_chk_warnings", "경고_항목"),
    ("step5_chk_partial", "부분_갱신_한계"),
    ("step5_chk_auto", "자동검증_미실시_인지"),
]


# ── 세션 상태 ────────────────────────────────────────────────

if "step" not in st.session_state:
    st.session_state.step = 1
if "df" not in st.session_state:
    st.session_state.df = None
if "filename" not in st.session_state:
    st.session_state.filename = None
if "step2_confirmed" not in st.session_state:
    st.session_state.step2_confirmed = False
if "step2_confirmed_info" not in st.session_state:
    st.session_state.step2_confirmed_info = None
if "run_dir" not in st.session_state:
    st.session_state.run_dir = None
if "calc_result" not in st.session_state:
    st.session_state.calc_result = None
if "calc_error" not in st.session_state:
    st.session_state.calc_error = None
if "calc_sql_log" not in st.session_state:
    st.session_state.calc_sql_log = None
if "comparison_result" not in st.session_state:
    st.session_state.comparison_result = None
if "comparison_error" not in st.session_state:
    st.session_state.comparison_error = None
if "validation_result" not in st.session_state:
    st.session_state.validation_result = None
if "validation_error" not in st.session_state:
    st.session_state.validation_error = None
if "step5_confirmed" not in st.session_state:
    st.session_state.step5_confirmed = False
if "step5_confirmed_info" not in st.session_state:
    st.session_state.step5_confirmed_info = None
if "report_md" not in st.session_state:
    st.session_state.report_md = None
if "report_merge_status" not in st.session_state:
    st.session_state.report_merge_status = None
if "loaded_run" not in st.session_state:
    st.session_state.loaded_run = False
if "email_draft" not in st.session_state:
    st.session_state.email_draft = None
if "approved" not in st.session_state:
    st.session_state.approved = False
if "approved_info" not in st.session_state:
    st.session_state.approved_info = None


def reset_downstream_state() -> None:
    """파일이 바뀌면(또는 제거되면) 1단계 이후 상태를 전부 초기화한다.

    게이트 승인 상태(step2_confirmed)와 run_dir, 계산·전월 비교·검증 결과도 여기
    포함된다 — 파일이 바뀌면 그 승인·계산 결과는 더 이상 이 파일에 대한 것이
    아니게 되므로 함께 잠가야 한다. 이미 만들어진 run 폴더 자체는 지우지
    않는다(기록 보존).
    """
    st.session_state.df = None
    st.session_state.step = 1
    st.session_state.step2_confirmed = False
    st.session_state.step2_confirmed_info = None
    st.session_state.run_dir = None
    st.session_state.calc_result = None
    st.session_state.calc_error = None
    st.session_state.calc_sql_log = None
    st.session_state.comparison_result = None
    st.session_state.comparison_error = None
    st.session_state.validation_result = None
    st.session_state.validation_error = None
    st.session_state.step5_confirmed = False
    st.session_state.step5_confirmed_info = None
    st.session_state.report_md = None
    st.session_state.report_merge_status = None
    st.session_state.loaded_run = False
    st.session_state.email_draft = None
    st.session_state.approved = False
    st.session_state.approved_info = None
    st.session_state.pop("extend_range_checkbox", None)
    for key, _ in _STEP5_CHECKS:
        st.session_state.pop(key, None)


# ── 카탈로그 로딩 ─────────────────────────────────────────────

@st.cache_data
def load_catalog(path_str: str) -> dict | None:
    path = Path(path_str)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


# ── CSV 로딩 ──────────────────────────────────────────────────

def load_csv(uploaded_file) -> pd.DataFrame:
    """utf-8-sig로 먼저 시도하고, 실패하면 cp949로 재시도한다."""
    uploaded_file.seek(0)
    try:
        return pd.read_csv(uploaded_file, encoding="utf-8-sig")
    except UnicodeDecodeError:
        uploaded_file.seek(0)
        return pd.read_csv(uploaded_file, encoding="cp949")


def load_csv_from_path(path: Path) -> pd.DataFrame:
    """load_csv와 같은 인코딩 순서를 파일 경로 입력에 대해 쓴다 — "기존 실행
    불러오기"가 run 폴더에 저장된 원본 CSV(UploadedFile이 아니라 Path)를 다시
    읽을 때 쓴다.
    """
    try:
        return pd.read_csv(path, encoding="utf-8-sig")
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="cp949")


# ── 2단계 렌더링 ─────────────────────────────────────────────
#
# pipeline/profile.py의 판정 결과("계산가능"/"유효구간 확장 필요"/"이 파일과 무관"/
# "판정 불가")를 화면의 4색 체계(통과/경고/차단/데이터없음)로 옮겨 매핑한다.
# 두 어휘가 다른 이유: profile.py는 판정 로직에 필요한 만큼만 구체적인 이름을 쓰고,
# 화면은 CLAUDE.md 7절의 공통 색 대응을 그대로 따라야 하기 때문이다.

_METRIC_STATUS_DISPLAY = {
    "계산가능": ("계산가능", "통과"),
    "유효구간 확장 필요": ("유효구간 확장 필요", "경고"),
    "이 파일과 무관": ("이 파일과 무관", "데이터없음"),
    "판정 불가": ("계산불가", "차단"),
}


def _metric_status_badge(status: str) -> str:
    label, color_status = _METRIC_STATUS_DISPLAY.get(status, (status, "데이터없음"))
    return common.status_badge(label, color_status)


def _build_metric_table_html(rows: list[dict], table_name: str) -> str:
    """지표 판정 결과를 HTML 표로 만든다.

    st.dataframe은 canvas 기반이라 배지에 필요한 색·모양의 CSS를 못 먹인다
    (DESIGN.md 1절 표 스타일링 항목과 같은 이유). 그래서 커스텀 HTML 표로 직접 그린다.
    """

    def esc(x) -> str:
        return html.escape(str(x))

    parts = [
        '<table style="width:100%;border-collapse:collapse;font-size:0.9em;">',
        "<thead><tr>"
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">지표명</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">metric_id</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">상태</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">이유</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">원천</th>'
        "</tr></thead><tbody>",
    ]

    for r in rows:
        reason = r["이유"]
        # 부분갱신 지표는 "이 원천은 이번 업로드에 포함되지 않았다"를 구체적으로 짚어준다 —
        # "계산가능"이어도 원천 일부가 예전 상태 그대로라는 걸 놓치기 쉽기 때문이다.
        if r["부분갱신여부"] and r["상태"] in ("계산가능", "유효구간 확장 필요"):
            others = [s for s in r["원천"] if s != table_name]
            if others:
                reason += f" · {', '.join(others)}는 갱신되지 않음"

        parts.append(
            "<tr>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{esc(r["지표명"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;color:#64748b;">{esc(r["metric_id"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{_metric_status_badge(r["상태"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{esc(reason)}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;color:#64748b;">{esc(", ".join(r["원천"]))}</td>'
            "</tr>"
        )

    parts.append("</tbody></table>")
    return "".join(parts)


# ── 2단계 계산 결과 렌더링 ────────────────────────────────────────
#
# pipeline/calculate.py가 돌려주는 status("OK"/"구간확장"/"표본부족"/"계산오류"/
# "유효구간 밖")도 지표 판정 때와 같은 이유로 화면의 4색 체계로 옮겨 매핑한다.

_CALC_STATUS_DISPLAY = {
    "OK": ("OK", "통과"),
    "구간확장": ("구간확장", "경고"),
    "표본부족": ("표본부족", "경고"),
    "계산오류": ("계산오류", "차단"),
    "유효구간 밖": ("유효구간 밖", "데이터없음"),
}

def _calc_status_badge(status: str) -> str:
    label, color_status = _CALC_STATUS_DISPLAY.get(status, (status, "데이터없음"))
    return common.status_badge(label, color_status)


# 지표 값 표시 종류 판별·서식은 common.py로 옮겼다 — pipeline/report.py(6단계)도
# 같은 로직을 써야 화면과 리포트의 표시가 어긋나지 않는다(CLAUDE.md 7절).
_extract_ref = common.extract_ref
_display_kind = common.display_kind
_format_metric_value = common.format_metric_value


def _format_sample(sample_size, min_sample) -> str:
    if sample_size is None or (isinstance(sample_size, float) and pd.isna(sample_size)):
        return "-"
    text = f"{sample_size:,.0f}"
    if min_sample is not None and not (isinstance(min_sample, float) and pd.isna(min_sample)):
        text += f" (최소 {min_sample:,.0f})"
    return text


def _build_calc_result_table_html(rows_df: pd.DataFrame, metrics_catalog: dict) -> str:
    """계산 결과 표를 HTML로 그린다 — 이유는 지표 판정 표와 같다(배지 CSS는 캔버스 표에 못 먹임)."""

    def esc(x) -> str:
        return html.escape(str(x))

    parts = [
        '<table style="width:100%;border-collapse:collapse;font-size:0.9em;">',
        "<thead><tr>"
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">지표명</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">값</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">표본</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">상태</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">원천</th>'
        "</tr></thead><tbody>",
    ]

    for _, r in rows_df.iterrows():
        entry = metrics_catalog.get(r["metric_id"], {})
        name_cell = esc(r["지표명"])
        if r["부분갱신"]:
            name_cell += " " + common.status_badge("부분갱신", "데이터없음")

        parts.append(
            "<tr>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{name_cell}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">'
            f'{esc(_format_metric_value(entry, r["value"], metrics_catalog))}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;color:#64748b;">'
            f'{esc(_format_sample(r["sample_size"], r["min_sample"]))}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{_calc_status_badge(r["status"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;color:#64748b;">{esc(r["원천"])}</td>'
            "</tr>"
        )

    parts.append("</tbody></table>")
    return "".join(parts)


def _render_sql_section(rows_df: pd.DataFrame, sql_log: dict | None) -> None:
    """계산 결과 표 바로 아래, 접힌 expander로 실제 실행된 SQL을 보여준다.

    sql_log는 pipeline/calculate.py가 실행 도중 직접 기록한 것이다 — 화면에
    보여주려고 나중에 다시 조립한 SQL이 아니라, 그 계산이 실제로 돌린 쿼리
    그대로다. 파생형·변화율형(예: arpu, mrr_growth_rate)은 자기 자신의 쿼리가
    없다 — 재귀로 계산한 의존 지표(billed_revenue_active, active_customers_contract
    등)의 쿼리가 각자의 항목에 남아 있으므로, 그쪽을 펼쳐 보면 된다.
    """
    with st.expander("실행된 SQL 쿼리 보기", expanded=False):
        if not sql_log:
            st.caption("기록된 쿼리가 없습니다.")
            return

        for _, r in rows_df.iterrows():
            key = (r["metric_id"], r["month"])
            queries = sql_log.get(key)

            st.markdown(f"**{r['지표명']}** (`{r['metric_id']}` · {r['month']})")
            if not queries:
                st.caption("이 지표는 자체 쿼리가 없습니다 — 다른 지표의 계산 결과를 조합해서 구합니다.")
                continue
            for sql in queries:
                st.code(sql, language="sql")


# ── 2단계 전월 대비 렌더링 ────────────────────────────────────────
#
# pipeline/compare.py는 metrics_catalog를 받지 않아 "유형"이 정확히 "비율형"인
# 지표만 퍼센트포인트 단위로 판단한다(모듈 자체 docstring에 명시된 제약). 여기
# app.py 쪽은 metrics_catalog를 이미 들고 있으므로, 화면 표시만큼은 계산
# 구조까지 보는 _display_kind로 판단한다 — monthly_churn_rate처럼 "파생형"으로
# 분류된 비율성 지표도 "+2.4%p"처럼 정확히 보이게 하기 위해서다.

def _format_change_cell(entry: dict, row, metrics_catalog: dict) -> str:
    당월, 전월 = row["당월"], row["전월"]
    if pd.isna(당월) or pd.isna(전월):
        return "-"

    if _display_kind(entry, metrics_catalog) == "비율":
        pp = (당월 - 전월) * 100
        sign = "+" if pp >= 0 else ""
        return f"{sign}{pp:.1f}%p"

    절대변화 = row["절대변화"]
    if pd.isna(절대변화):
        return "-"
    if 절대변화 > 0:
        arrow = "▲"
    elif 절대변화 < 0:
        arrow = "▼"
    else:
        arrow = "―"
    return f"{arrow} {_format_metric_value(entry, abs(절대변화), metrics_catalog)}"


def _format_rate_cell(rate) -> str:
    """방향(부호)만 색으로 표시한다 — 이 지표에 증가가 좋은지 나쁜지는 여기서 판단하지
    않는다. 그 해석은 리포트(6단계)에서 사람이 문장으로 쓸 몫이다.
    """
    text = common.format_rate_change(rate)
    if text is None:
        return '<span style="color:#64748b;">-</span>'
    color = common.COLOR_OK if rate >= 0 else common.COLOR_BLOCK
    return f'<span style="color:{color};font-weight:600;">{text}</span>'


def _build_comparison_table_html(comparison_df: pd.DataFrame, metrics_catalog: dict) -> str:
    def esc(x) -> str:
        return html.escape(str(x))

    parts = [
        '<table style="width:100%;border-collapse:collapse;font-size:0.9em;">',
        "<thead><tr>"
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">지표명</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">당월</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">전월</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">변화</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">변화율</th>'
        "</tr></thead><tbody>",
    ]

    for _, r in comparison_df.iterrows():
        entry = metrics_catalog.get(r["metric_id"], {})
        당월_text = esc(_format_metric_value(entry, r["당월"], metrics_catalog))
        전월_text = esc(_format_metric_value(entry, r["전월"], metrics_catalog))

        if str(r["비교상태"]).startswith("비교 불가"):
            reason = str(r["비교상태"]).split("—", 1)[-1].strip()
            change_cell = common.status_badge("비교 불가", "데이터없음")
            rate_cell = f'<span style="color:#64748b;font-size:0.85em;">{esc(reason)}</span>'
        else:
            change_cell = esc(_format_change_cell(entry, r, metrics_catalog))
            rate_cell = _format_rate_cell(r["상대변화율"])

        parts.append(
            "<tr>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{esc(r["지표명"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{당월_text}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{전월_text}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{change_cell}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{rate_cell}</td>'
            "</tr>"
        )

    parts.append("</tbody></table>")
    return "".join(parts)


# ── 3단계 렌더링 ─────────────────────────────────────────────
#
# pipeline/validate.py의 "판정" 값(통과/경고/차단)은 CLAUDE.md 7절 색 대응
# 어휘와 이미 정확히 같은 문자열이라, 지표 판정·계산 결과 때와 달리 번역
# 딕셔너리 없이 common.status_badge(판정, 판정)를 그대로 쓸 수 있다.

def _scope_validation(summary: dict, computable_ids: set[str]) -> dict:
    """validate_all()은 metrics_catalog 전체(의존 지표 포함)로 돌기 때문에,
    화면에는 사용자가 실제로 "계산 대상"으로 확정한 지표(+대상지표가 없는
    전역 검증 항목)만 추려서 보여준다. 전체판정·차단수·경고수도 이 범위로
    다시 센다 — 안 보이는 지표의 경고 때문에 4단계가 막히면 사용자가 이유를
    화면에서 확인할 수 없다.
    """
    items = [r for r in summary["항목별_결과"] if r["대상지표"] is None or r["대상지표"] in computable_ids]
    차단수 = sum(1 for r in items if r["판정"] == "차단")
    경고수 = sum(1 for r in items if r["판정"] == "경고")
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
        "항목별_결과": items,
        "자동검증하지_않은_것": summary["자동검증하지_않은_것"],
    }


def _build_overall_verdict_html(전체판정: str, 차단수: int, 경고수: int) -> str:
    color = common.status_color(전체판정)
    return (
        f'<div style="padding:20px 24px;border-radius:12px;background-color:{color}1a;'
        f'border:2px solid {color};text-align:center;">'
        f'<div style="font-size:1.9em;font-weight:800;color:{color};">{html.escape(전체판정)}</div>'
        f'<div style="margin-top:4px;color:{color};font-weight:600;">차단 {차단수}건, 경고 {경고수}건</div>'
        "</div>"
    )


def _build_validation_table_html(rows: list[dict]) -> str:
    def esc(x) -> str:
        return html.escape(str(x)) if x is not None and not (isinstance(x, float) and pd.isna(x)) else "-"

    parts = [
        '<table style="width:100%;border-collapse:collapse;font-size:0.9em;">',
        "<thead><tr>"
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">검증</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">대상</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">판정</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">상세</th>'
        "</tr></thead><tbody>",
    ]

    for r in rows:
        parts.append(
            "<tr>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{esc(r["검증명"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;color:#64748b;">{esc(r["대상지표"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{common.status_badge(r["판정"], r["판정"])}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{esc(r["상세"])}</td>'
            "</tr>"
        )

    parts.append("</tbody></table>")
    return "".join(parts)


def _build_not_validated_html(items: list[str]) -> str:
    color = common.COLOR_NONE
    lines = "".join(f"<li>{html.escape(x)}</li>" for x in items)
    return (
        f'<div style="padding:14px 18px;border-radius:8px;background-color:{color}1a;border:1px solid {color};">'
        f'<div style="font-weight:600;color:{color};margin-bottom:6px;">이 검증은 수행되지 않았습니다</div>'
        f'<ul style="margin:0 0 8px 20px;color:{color};">{lines}</ul>'
        f'<div style="font-size:0.85em;color:{color};">'
        "이 항목들은 판단이 필요해 자동화하지 않았습니다. 리포트 한계 절에 명시됩니다."
        "</div></div>"
    )


def render_step3() -> None:
    """3단계: 계산 결과의 기계적 검증. 확정 게이트에서 계산이 끝나면 자동으로
    실행된 결과(session_state.validation_result)를 그대로 그린다 — 여기서
    다시 계산하지 않는다.

    차단이 하나라도 있으면 4단계로 넘어가지 못한다는 사실만 알리고 멈춘다.
    "차단을 무시하고 진행" 버튼은 만들지 않는다(CLAUDE.md 9절: 검증을 안 거친
    숫자가 리포트에 들어가면 안 된다) — 막힌 걸 풀려면 2단계로 돌아가 원인을
    고치고 다시 확정해야 한다.
    """
    validation_error = st.session_state.validation_error
    validation_result = st.session_state.validation_result

    if validation_error is not None:
        st.error(f"검증을 실행하지 못했습니다.\n\n{validation_error['message']}")
        return

    if validation_result is None:
        st.markdown(common.status_badge("대기", "대기"), unsafe_allow_html=True)
        return

    info = st.session_state.step2_confirmed_info or {}
    computable_ids = {m["metric_id"] for m in info.get("계산_대상_지표", [])}
    scoped = _scope_validation(validation_result, computable_ids)

    st.markdown(
        _build_overall_verdict_html(scoped["전체판정"], scoped["차단수"], scoped["경고수"]),
        unsafe_allow_html=True,
    )

    st.subheader("검증 항목별 결과")
    warn_or_block = [r for r in scoped["항목별_결과"] if r["판정"] in ("경고", "차단")]
    passed = [r for r in scoped["항목별_결과"] if r["판정"] == "통과"]

    if warn_or_block:
        st.markdown(_build_validation_table_html(warn_or_block), unsafe_allow_html=True)
    else:
        st.caption("경고·차단 항목 없음")

    with st.expander(f"통과 항목 ({len(passed)}건)", expanded=False):
        if passed:
            st.markdown(_build_validation_table_html(passed), unsafe_allow_html=True)
        else:
            st.caption("없음")

    st.subheader("자동 검증하지 않은 항목")
    st.markdown(_build_not_validated_html(scoped["자동검증하지_않은_것"]), unsafe_allow_html=True)

    if scoped["전체판정"] == "차단":
        st.error(
            f"차단 {scoped['차단수']}건이 있어 4단계(대시보드)로 진행할 수 없습니다. "
            "위 표에서 차단 항목을 확인하고 원인을 해결한 뒤 2단계부터 다시 진행하세요."
        )


# ── 4단계 렌더링 (상단 영역) ────────────────────────────────────

_DASHBOARD_CARD_METRICS = ["billed_revenue", "active_customers_contract", "arpu", "avg_data_usage"]


def _render_metric_card(col, metric_id: str, calc_result: pd.DataFrame, comparison_result, metrics_catalog: dict, table_name: str | None) -> None:
    """카드 1개. 지표명·당월 값(서식 적용)·delta(전월 대비 상대변화율)만 보여준다.

    카드에 해석 문장을 넣지 않는다(개념 3절) — "왜 이 값인지"는 사람이 리포트에서
    쓸 몫이지, 앱이 대신 판단해 문장으로 얹지 않는다. delta_color="normal"로
    둬서 증가/감소의 좋고 나쁨을 앱이 판단하지 않는다 — Streamlit이 부호만 보고
    자동으로 화살표·색을 붙인다.
    """
    entry = (metrics_catalog or {}).get(metric_id, {})
    지표명 = entry.get("지표명", metric_id)

    row = None
    if calc_result is not None:
        matches = calc_result[calc_result["metric_id"] == metric_id]
        if not matches.empty:
            row = matches.iloc[0]

    value_text = _format_metric_value(entry, row["value"], metrics_catalog, abbreviate=True) if row is not None else "-"

    delta_text = None
    if comparison_result is not None and not comparison_result.empty:
        cmatches = comparison_result[comparison_result["metric_id"] == metric_id]
        if not cmatches.empty:
            delta_text = common.format_rate_change(cmatches.iloc[0]["상대변화율"])

    with col:
        st.metric(지표명, value_text, delta=delta_text, delta_color="normal")
        if row is not None and bool(row.get("부분갱신")):
            sources = [s.strip() for s in str(row.get("원천", "")).split(",") if s.strip()]
            others = [s for s in sources if s != table_name]
            if others:
                st.caption(f"부분 갱신 — {', '.join(others)}는 이번 업로드에 포함되지 않음")


def _build_full_metrics_table_html(
    calc_result: pd.DataFrame,
    comparison_result: pd.DataFrame | None,
    metrics_catalog: dict,
    computable_ids: set[str],
    table_name: str | None,
    threshold: float,
) -> str:
    """대시보드 하단 전체 지표 표. 계산 결과(당월·표본·상태)와 전월 비교(전월·변화·
    변화율)를 metric_id로 합쳐서 한 줄에 보여준다 — 핵심 카드 4개도 포함해서
    "계산된 지표 전체"를 빠짐없이 담는다.

    상대변화율 절대값이 지표별 임계값 이상인 행은 옅은 amber 배경으로 강조한다 —
    pipeline/validate.py의 check_month_over_month가 "경고"로 잡는 것과 정확히
    같은 기준(정의서 "변동임계값" 우선, 없으면 threshold=config.MOM_THRESHOLD)을
    써야 한다. 여기서 다른 기준으로 강조하면 3단계 검증 결과와 화면 색이
    어긋난다(CLAUDE.md 7절: 화면과 문서의 시각 언어 일치).
    """

    def esc(x) -> str:
        return html.escape(str(x)) if x is not None and not (isinstance(x, float) and pd.isna(x)) else "-"

    rows_calc = calc_result[calc_result["metric_id"].isin(computable_ids)]

    parts = [
        '<table style="width:100%;border-collapse:collapse;font-size:0.9em;">',
        "<thead><tr>"
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">지표명</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">당월</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">전월</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">변화</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">변화율</th>'
        '<th style="text-align:right;padding:6px 8px;border-bottom:2px solid #e2e8f0;">표본</th>'
        '<th style="text-align:left;padding:6px 8px;border-bottom:2px solid #e2e8f0;">상태</th>'
        "</tr></thead><tbody>",
    ]

    for _, r in rows_calc.iterrows():
        metric_id = r["metric_id"]
        entry = metrics_catalog.get(metric_id, {})

        comp_row = None
        if comparison_result is not None and not comparison_result.empty:
            m = comparison_result[comparison_result["metric_id"] == metric_id]
            if not m.empty:
                comp_row = m.iloc[0]

        당월_text = esc(_format_metric_value(entry, r["value"], metrics_catalog))
        rate = None

        if comp_row is not None and not str(comp_row["비교상태"]).startswith("비교 불가"):
            전월_text = esc(_format_metric_value(entry, comp_row["전월"], metrics_catalog))
            change_cell = esc(_format_change_cell(entry, comp_row, metrics_catalog))
            rate = comp_row["상대변화율"]
            rate_cell = _format_rate_cell(rate)
        elif comp_row is not None:
            reason = str(comp_row["비교상태"]).split("—", 1)[-1].strip()
            전월_text = "-"
            change_cell = common.status_badge("비교 불가", "데이터없음")
            rate_cell = f'<span style="color:#64748b;font-size:0.85em;">{esc(reason)}</span>'
        else:
            전월_text = "-"
            change_cell = "-"
            rate_cell = "-"

        row_threshold, _ = validate._mom_threshold(metrics_catalog, metric_id, threshold)
        highlight = rate is not None and pd.notna(rate) and abs(rate) >= row_threshold
        row_style = f' style="background-color:{common.COLOR_WARN}1a;"' if highlight else ""

        name_cell = esc(r["지표명"])
        if r["부분갱신"]:
            sources = [s.strip() for s in str(r.get("원천", "")).split(",") if s.strip()]
            others = [s for s in sources if s != table_name]
            tooltip = f"부분 갱신 — {', '.join(others)}는 이번 업로드에 포함되지 않음" if others else "부분 갱신"
            name_cell += f' <span title="{html.escape(tooltip)}">{common.status_badge("부분갱신", "데이터없음")}</span>'

        sample_text = esc(_format_sample(r["sample_size"], r["min_sample"]))

        parts.append(
            f"<tr{row_style}>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{name_cell}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{당월_text}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{전월_text}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{change_cell}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;">{rate_cell}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;text-align:right;color:#64748b;">{sample_text}</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #f1f5f9;">{_calc_status_badge(r["status"])}</td>'
            "</tr>"
        )

    parts.append("</tbody></table>")
    return "".join(parts)


def _build_irrelevant_metrics_html(items: list[dict]) -> str:
    def esc(x) -> str:
        return html.escape(str(x))

    lines = "".join(f"<li><strong>{esc(r['지표명'])}</strong> (`{esc(r['metric_id'])}`) — {esc(r['이유'])}</li>" for r in items)
    return f'<ul style="margin:0 0 0 20px;">{lines}</ul>'


def _build_partial_update_notice_html(partial_items: list[dict], table_name: str | None) -> str:
    """부분 갱신 지표가 있으면 slate 박스로 이유를 설명한다.

    지표명이나 테이블명을 하드코딩하지 않는다 — session_state에 남은 실제
    판정 결과(부분_갱신_지표, 판정_테이블)에서 그대로 뽑아 문장을 조립한다.
    이번 업로드에 없는 테이블(원천 중 판정_테이블이 아닌 것들)이 실제로 무엇인지는
    그때그때 다르므로 매번 다시 계산해야 한다.

    partial_items의 "원천"은 profile.judge_metrics가 만든 list[str] 그대로다
    (calculate.py 산출물의 "원천"은 ", "로 합친 문자열이라 모양이 다르다 — 여기서
    문자열로 착각해 split하면 "['customers', ...]"처럼 깨진다).
    """
    지표_목록 = ", ".join(f"`{r['metric_id']}`" for r in partial_items)
    원천_집합: set[str] = set()
    for r in partial_items:
        원천_집합.update(r.get("원천") or [])
    원천_집합.discard(table_name or "")
    다른_원천 = ", ".join(f"`{s}`" for s in sorted(원천_집합)) or "다른 원천 테이블"

    color = common.COLOR_NONE
    return (
        f'<div style="padding:14px 18px;border-radius:8px;background-color:{color}1a;border:1px solid {color};">'
        f'<span style="color:{color};">'
        f"{지표_목록}는 {다른_원천} 테이블을 함께 사용합니다. "
        f"업로드된 것은 `{html.escape(table_name or '판정 테이블')}`뿐이므로 {다른_원천}는 이전 상태를 반영합니다."
        "</span></div>"
    )


# ── 4단계 추이 차트 ──────────────────────────────────────────────
#
# 6주차 Day2 개념 D-2 "추이 차트가 거짓말하는 세 가지 방식"을 그대로 지킨다.
# ① 이중 축은 차트 2에서만 쓰고, 두 축 범위를 데이터로 직접 계산해 코드에 명시한다
#    (자동 스케일에 맡기지 않는다 — 자동이면 데이터가 바뀔 때마다 두 선이 우연히
#    겹치거나 벌어져 보이는 인상이 달라진다).
# ② 6개월로는 계절성을 판별할 수 없으므로 추세선(회귀선·이동평균 등)을 넣지
#    않는다 — 실제 값을 잇는 선은 추세선이 아니라 원자료 그 자체다.
# ③ 유효구간 밖인 달을 0으로 그리면 없는 급락이 생긴다. value를 None으로 두고
#    connectgaps=False로 선을 끊는다.

@st.cache_data(show_spinner=False)
def _load_trend_data(
    metric_ids: tuple[str, ...],
    end_period: str,
    months: int,
    staging_map: dict,
    override: bool,
    _client,
) -> pd.DataFrame:
    """pipeline/charts.py의 build_trend를 캐싱해서 부른다.

    override는 2단계 게이트에서 승인된 값을 그대로 받아 당월(end_period)
    계산에만 적용한다(charts.build_trend 참고) — 캐시 키에 영향을 주므로
    밑줄을 붙이지 않는다: 같은 파일이라도 이번 실행에서 확장 승인을 받았는지
    여부에 따라 당월 값이 달라지기 때문이다.

    _client는 이름 앞에 밑줄을 붙였다 — Streamlit의 st.cache_data는 밑줄로
    시작하는 인자를 캐시 키 계산에서 제외한다. BigQuery 클라이언트는 매번
    새로 만들어져도(reference가 달라도) "같은 요청"으로 취급해야 캐시가 실제로
    효과가 있다 — 클라이언트 객체 자체를 해시하려 들면 매번 캐시 미스가 난다.

    progress_callback은 일부러 받지 않는다 — st.cache_data로 감싼 함수 안에서
    호출 범위 밖에서 만든 위젯(예: st.progress로 만든 progress_bar)을 건드리면,
    두 번째로 같은 (metric_ids, end_period, ...) 조합이 들어와 캐시가 그대로
    "재생"될 때 그 위젯이 이번 세션에는 없어서 Streamlit이
    "a streamlit element is called on some layout block created outside the
    function" 에러를 던진다(실제로 재현해서 확인함 — 같은 파일로 두 번째
    세션에서 추이 계산이 통째로 실패했었다). 그래서 진행률 표시는 이 함수
    바깥(render_trend_charts)에서 st.spinner로 감싸는 방식으로만 한다.
    """
    return charts.build_trend(list(metric_ids), end_period, months, staging_map, _client, override=override)


def _axis_range(trend_df: pd.DataFrame, metric_ids: list[str], scale: float = 1.0, pad_ratio: float = 0.1) -> tuple[float, float]:
    """실제 데이터 범위에 여백을 두고 계산한다 — Plotly의 자동 스케일에 맡기지 않고
    fig.update_layout(yaxis=dict(range=[...]))에 그대로 넣을 값이다.
    """
    values = trend_df[trend_df["metric_id"].isin(metric_ids)]["value"].dropna() * scale
    if values.empty:
        return (0.0, 1.0)
    lo, hi = float(values.min()), float(values.max())
    span = hi - lo
    pad = span * pad_ratio if span > 0 else (abs(hi) * pad_ratio or 1.0)
    return (lo - pad, hi + pad)


def _trend_trace(trend_df: pd.DataFrame, metric_id: str, label: str, color: str, end_period: str, scale: float = 1.0, yaxis: str = "y") -> go.Scatter:
    """지표 하나의 추이 선 하나. 값이 없는 달(유효구간 밖 등)은 None으로 남겨
    connectgaps=False가 실제로 선을 끊게 한다 — 0으로 채우지 않는다. 당월
    (end_period)만 별표 마커로 크게 강조해, 이번 업로드로 계산된 지점임을
    표시한다.
    """
    sub = trend_df[trend_df["metric_id"] == metric_id].sort_values("month")
    y = [None if pd.isna(v) else v * scale for v in sub["value"]]
    is_current = sub["month"] == end_period

    return go.Scatter(
        x=sub["month"],
        y=y,
        mode="lines+markers",
        name=label,
        line=dict(color=color, width=2),
        marker=dict(
            size=[14 if cur else 7 for cur in is_current],
            symbol=["star" if cur else "circle" for cur in is_current],
            color=color,
            line=dict(width=1, color="white"),
        ),
        connectgaps=False,
        yaxis=yaxis,
        hovertemplate=f"{label}: %{{y:,.2f}}<extra></extra>",
    )


def _apply_common_layout(fig: go.Figure) -> None:
    fig.update_layout(
        margin=dict(l=10, r=10, t=10, b=10),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0),
        hovermode="x unified",
        xaxis=dict(title="월"),
        height=320,
    )


def _render_axis_range_learning_comparison(trend_df: pd.DataFrame, end_period: str) -> None:
    """D-2 ①("이중 축으로 상관을 만들어낼 수 있다")을 직접 눈으로 보여주는 학습용 비교.

    6주차 Day2 교안: "이 비교는 학습용이므로 실제 대시보드에는 남기지 않는다.
    확인한 뒤 접힌 상태로 두고 캡션에 '학습용 비교'라고 표시한다." — 그래서
    기본 접힌 expander에 두고 라벨에 "학습용"을 명시한다. 위 차트 2와 똑같이
    avg_data_usage(좌축)·low_usage_customer_rate(우축) 두 선을 그대로 그리고,
    **좌축 범위만** 두 가지로 바꾼다 — 우축 범위는 두 미니 차트에서 고정해
    변수를 하나로만 좁힌다. 같은 두 선인데 좌축을 어디에 맞추느냐에 따라
    "교차점"이 생겼다 없어졌다 하는 것처럼 보인다는 것 자체가 "이중 축은
    두 선을 실제로 관계없어도 교차·상관처럼 보이게 만들 수 있다"는 규칙의
    근거다.
    """
    y2_lo, y2_hi = _axis_range(trend_df, ["low_usage_customer_rate"], scale=100)

    with st.expander("학습용 비교 — 좌축 범위가 인상을 바꾼다", expanded=False):
        col_a, col_b = st.columns(2)

        for col, label, y_range in (
            (col_a, "A안 — 좌축 20~24 GB (데이터 범위에 딱 맞춤)", (20, 24)),
            (col_b, "B안 — 좌축 0~50 GB (0에서 시작)", (0, 50)),
        ):
            fig = go.Figure()
            fig.add_trace(
                _trend_trace(trend_df, "avg_data_usage", "평균 데이터 사용량", common.CHART_COLOR_A, end_period, yaxis="y")
            )
            fig.add_trace(
                _trend_trace(
                    trend_df, "low_usage_customer_rate", "저사용 고객 비율", common.CHART_COLOR_B, end_period,
                    scale=100, yaxis="y2",
                )
            )
            fig.update_layout(
                yaxis=dict(title="GB", range=list(y_range)),
                yaxis2=dict(title="%", range=[y2_lo, y2_hi], overlaying="y", side="right"),
                showlegend=False,
            )
            _apply_common_layout(fig)
            fig.update_layout(height=260)
            with col:
                st.markdown(f"**{label}**")
                st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})

        st.caption(
            "어느 쪽도 거짓이 아닙니다 — 두 차트 다 같은 두 선을 정확히 그립니다. 그런데 A안(20~24)은 "
            "두 선이 뚜렷하게 교차하며 반대로 움직이는 것처럼, B안(0~50)은 평균 데이터 사용량 쪽이 "
            "거의 평평해 교차가 흐릿하게 보입니다. 좌축 범위만 바꿨을 뿐인데 '두 지표가 관계있어 "
            "보이는 정도'가 달라집니다. 그래서 축 범위를 자동 스케일에 맡기지 않고 명시하는 것이 "
            "유일한 방어입니다 — 위 '사용량 · 저사용 비율' 차트의 실제 축 범위는 캡션에 그대로 적혀 "
            "있습니다."
        )


def render_trend_charts(metrics_catalog: dict | None, table_name: str | None, end_period: str, range_override: bool) -> None:
    """4단계 상단 카드 아래에 3개의 추이 차트를 그린다.

    range_override는 2단계 게이트에서 승인된 유효구간 확장 여부다 — 당월
    카드에 이미 반영된 그 승인을, 추이 차트의 당월 지점에도 그대로 적용한다
    (charts.build_trend 참고). 과거 달에는 적용되지 않는다.
    """
    metric_ids = (
        "billed_revenue",
        "billed_revenue_active",
        "avg_data_usage",
        "low_usage_customer_rate",
        "active_customers_contract",
        "active_users_product",
    )
    staging_map = {table_name: f"{config.STAGING_PREFIX}{table_name}"} if table_name else {}

    st.subheader("추이")

    try:
        client = calculate.get_bq_client()
        with st.spinner(f"추이 계산 중... (최근 {config.TREND_MONTHS}개월)"):
            trend_df = _load_trend_data(metric_ids, end_period, config.TREND_MONTHS, staging_map, range_override, client)
    except _AUTH_ERRORS as e:
        st.warning(f"추이를 계산하지 못했습니다 — BigQuery 인증 실패.\n\n{e}")
        return
    except Exception as e:
        st.warning(f"추이를 계산하지 못했습니다.\n\n{e}")
        return

    catalog = metrics_catalog or {}

    def 지표명(metric_id: str) -> str:
        return catalog.get(metric_id, {}).get("지표명", metric_id)

    # 차트 1 — 매출 추이 (단일 축, 원)
    fig1 = go.Figure()
    fig1.add_trace(_trend_trace(trend_df, "billed_revenue", 지표명("billed_revenue"), common.CHART_COLOR_A, end_period))
    fig1.add_trace(
        _trend_trace(trend_df, "billed_revenue_active", 지표명("billed_revenue_active"), common.CHART_COLOR_B, end_period)
    )
    y1_lo, y1_hi = _axis_range(trend_df, ["billed_revenue", "billed_revenue_active"])
    fig1.update_layout(yaxis=dict(title="원", range=[y1_lo, y1_hi]))
    _apply_common_layout(fig1)
    st.markdown("**매출 추이**")
    st.plotly_chart(fig1, use_container_width=True, config={"displayModeBar": False})
    st.caption(
        f"y축 범위: {common.format_money(y1_lo)} ~ {common.format_money(y1_hi)} (0에서 시작하지 않음) · "
        f"{end_period}은 업로드 파일로 계산, 그 이전은 기존 테이블"
    )

    # 차트 2 — 사용량·저사용 비율 (이중 축: 좌 GB, 우 %)
    fig2 = go.Figure()
    fig2.add_trace(_trend_trace(trend_df, "avg_data_usage", 지표명("avg_data_usage"), common.CHART_COLOR_A, end_period, yaxis="y"))
    fig2.add_trace(
        _trend_trace(
            trend_df, "low_usage_customer_rate", 지표명("low_usage_customer_rate"), common.CHART_COLOR_B, end_period,
            scale=100, yaxis="y2",
        )
    )
    y2a_lo, y2a_hi = _axis_range(trend_df, ["avg_data_usage"])
    y2b_lo, y2b_hi = _axis_range(trend_df, ["low_usage_customer_rate"], scale=100)
    fig2.update_layout(
        yaxis=dict(title="GB", range=[y2a_lo, y2a_hi]),
        yaxis2=dict(title="%", range=[y2b_lo, y2b_hi], overlaying="y", side="right"),
    )
    _apply_common_layout(fig2)
    st.markdown("**사용량 · 저사용 비율**")
    st.plotly_chart(fig2, use_container_width=True, config={"displayModeBar": False})
    st.caption(
        "좌축 GB / 우축 % — 축이 다르므로 두 선의 교차점은 의미가 없습니다. "
        f"좌축 범위 {y2a_lo:.1f}~{y2a_hi:.1f}GB, 우축 범위 {y2b_lo:.1f}~{y2b_hi:.1f}% · "
        f"{end_period}은 업로드 파일로 계산, 그 이전은 기존 테이블"
    )
    _render_axis_range_learning_comparison(trend_df, end_period)

    # 차트 3 — 활성 고객 추이 (단일 축, 명) — 계약 기준 vs 사용 기준
    fig3 = go.Figure()
    fig3.add_trace(
        _trend_trace(trend_df, "active_customers_contract", 지표명("active_customers_contract"), common.CHART_COLOR_A, end_period)
    )
    fig3.add_trace(
        _trend_trace(trend_df, "active_users_product", 지표명("active_users_product"), common.CHART_COLOR_B, end_period)
    )
    y3_lo, y3_hi = _axis_range(trend_df, ["active_customers_contract", "active_users_product"])
    fig3.update_layout(yaxis=dict(title="명", range=[y3_lo, y3_hi]))
    _apply_common_layout(fig3)
    st.markdown("**활성 고객 추이**")
    st.plotly_chart(fig3, use_container_width=True, config={"displayModeBar": False})
    st.caption(
        f"계약 기준(active_customers_contract)과 사용 기준(active_users_product)은 정의가 다른 지표입니다 — "
        f"y축 범위: {y3_lo:,.0f}명 ~ {y3_hi:,.0f}명 · {end_period}은 업로드 파일로 계산, 그 이전은 기존 테이블"
    )


def render_step4(metrics_catalog: dict | None) -> None:
    """4단계 상단 영역: 검증 요약 한 줄 + 이상 신호 + 핵심 지표 카드 4개.

    이 함수는 3단계가 "차단"이 아닐 때만 호출된다(호출부에서 막는다) — 검증을
    통과하지 못한 숫자를 대시보드에 올리지 않기 위해서다(CLAUDE.md 9절).
    """
    calc_result = st.session_state.calc_result
    comparison_result = st.session_state.comparison_result
    validation_result = st.session_state.validation_result
    info = st.session_state.step2_confirmed_info or {}
    computable_ids = {m["metric_id"] for m in info.get("계산_대상_지표", [])}
    table_name = info.get("판정_테이블")

    # 1) 상단 — 한눈에
    if validation_result is not None:
        scoped = _scope_validation(validation_result, computable_ids)
        verdict_badge = common.status_badge(scoped["전체판정"], scoped["전체판정"])
        st.markdown(
            f"{verdict_badge} &nbsp; **차단 {scoped['차단수']} / 경고 {scoped['경고수']}**",
            unsafe_allow_html=True,
        )

        mom_warnings = [
            r
            for r in scoped["항목별_결과"]
            if r["검증명"] == "전월 대비 이상 변동" and r["판정"] == "경고"
        ]
        if mom_warnings:
            st.markdown("**이상 신호**")
            for r in mom_warnings:
                rate_text = common.format_rate_change(r["값"]) or "변화율 확인 불가"
                st.markdown(f"- `{r['대상지표']}` {rate_text}")

    st.caption(f"대상 기간: {info.get('기간', '확인 불가')} · 카탈로그 생성일시: {(metrics_catalog or {}).get('_meta', {}).get('생성일시', '알 수 없음')}")

    st.divider()

    # 2) 핵심 지표 카드 4개
    cols = st.columns(4)
    for col, metric_id in zip(cols, _DASHBOARD_CARD_METRICS):
        _render_metric_card(col, metric_id, calc_result, comparison_result, metrics_catalog, table_name)

    # 2-1) 추이 차트
    if calc_result is not None and not calc_result.empty:
        st.divider()
        end_period = calc_result["month"].max()
        range_override = bool(info.get("유효구간_확장_승인", False))
        render_trend_charts(metrics_catalog, table_name, end_period, range_override)

    # 3) 전체 지표 표
    if calc_result is not None and computable_ids:
        st.divider()
        st.subheader("전체 지표")
        st.markdown(
            _build_full_metrics_table_html(
                calc_result, comparison_result, metrics_catalog or {}, computable_ids, table_name, config.MOM_THRESHOLD
            ),
            unsafe_allow_html=True,
        )

        irrelevant = info.get("무관_지표", [])
        with st.expander(f"이번 실행에서 계산하지 않은 지표 {len(irrelevant)}종", expanded=False):
            if irrelevant:
                st.markdown(_build_irrelevant_metrics_html(irrelevant), unsafe_allow_html=True)
            else:
                st.caption("없음")

        partial_items = info.get("부분_갱신_지표", [])
        if partial_items:
            st.markdown(_build_partial_update_notice_html(partial_items, table_name), unsafe_allow_html=True)

    # 4) 검증 상세 (3단계 결과를 여기서도 그대로 보여준다)
    #
    # render_step3()과 내용이 겹치지만 중복이 아니다 — 3단계는 검증 전용 화면으로
    # "문제를 찾는" 곳이고, 4단계는 결과 확인 화면으로 "전체를 한 번에 보는" 곳이다.
    # 게이트 2("내용·검증 결과 확인")에서 사람이 승인/반려를 판단할 때, 계산 결과와
    # 검증 상태를 보려고 3단계·4단계를 오가며 스크롤하게 만들면 안 된다 — 대시보드
    # 하나만 보고도 검증 상태를 알 수 있어야 한다. 그래서 여기서는 다시 계산하지
    # 않고 session_state.validation_result를 그대로 재사용해 같은 표를 그린다.
    if validation_result is not None:
        with st.expander("검증 상세", expanded=False):
            scoped = _scope_validation(validation_result, computable_ids)
            st.markdown(
                _build_overall_verdict_html(scoped["전체판정"], scoped["차단수"], scoped["경고수"]),
                unsafe_allow_html=True,
            )

            warn_or_block = [r for r in scoped["항목별_결과"] if r["판정"] in ("경고", "차단")]
            passed = [r for r in scoped["항목별_결과"] if r["판정"] == "통과"]

            st.markdown("**검증 항목별 결과**")
            if warn_or_block:
                st.markdown(_build_validation_table_html(warn_or_block), unsafe_allow_html=True)
            else:
                st.caption("경고·차단 항목 없음")

            if passed:
                # st.expander는 중첩할 수 없어서(Streamlit 제약), 3단계처럼 "통과 항목"을
                # 별도로 접어두지 않고 소제목만 붙여 이어서 보여준다 — 이 표 자체가
                # 이미 "검증 상세" expander 안에 있어 기본적으로 접혀 있다.
                st.markdown(f"통과 {len(passed)}건")
                st.markdown(_build_validation_table_html(passed), unsafe_allow_html=True)

            st.markdown("**자동 검증하지 않은 항목**")
            st.markdown(_build_not_validated_html(scoped["자동검증하지_않은_것"]), unsafe_allow_html=True)


# ── 5단계: 게이트 2(내용·검증 결과 확인) ─────────────────────────

def _build_step5_partial_summary(partial_items: list[dict], table_name: str | None) -> str:
    """부분 갱신 지표들의 "다른 원천" 목록을 짧은 한 줄로 압축한다.

    _build_partial_update_notice_html과 같은 이유로 원천을 리스트로 취급한다
    (profile.py가 만드는 partial_metrics의 "원천"은 리스트다 — calculate.py가
    만드는 comparison/metrics 쪽의 콤마-문자열 "원천"과는 타입이 다르다).
    """
    원천_집합: set[str] = set()
    for r in partial_items:
        원천_집합.update(r.get("원천") or [])
    others = sorted(s for s in 원천_집합 if s != table_name)
    return ", ".join(others) if others else "없음"


def render_step5(metrics_catalog: dict | None) -> None:
    """5단계 — 게이트 2("내용·검증 결과 확인"). 4단계가 "준비됨"(차단 없음)일 때만
    호출된다 — 차단 여부는 호출부(사이드바 로직과 같은 계산)가 먼저 걸러내고,
    차단이면 이 함수 자체를 부르지 않은 채 이유만 표시한다(render_step4의 차단
    처리와 같은 패턴).

    체크박스 4개는 항상 고정이다 — 이번 실행에 우연히 경고가 0건이거나 부분
    갱신 지표가 없어도 항목을 빼지 않고 "없음"으로 채워 그대로 보여준다.
    승인은 판정(진행/중단)만 하는 것이지 내용을 고르거나 입력하는 게 아니다
    (CLAUDE.md 2절) — 그래서 체크박스에 조건부 표시·자동 체크 같은 걸 두지 않는다.
    """
    if st.session_state.step5_confirmed:
        _render_step5_confirmed()
        return

    info = st.session_state.step2_confirmed_info or {}
    computable_ids = {m["metric_id"] for m in info.get("계산_대상_지표", [])}
    scoped = _scope_validation(st.session_state.validation_result, computable_ids)

    period_text = info.get("기간", "확인 불가")
    warn_rows = [r for r in scoped["항목별_결과"] if r["판정"] == "경고"]
    partial_items = info.get("부분_갱신_지표", [])
    partial_summary = _build_step5_partial_summary(partial_items, info.get("판정_테이블"))
    not_validated = scoped["자동검증하지_않은_것"]

    st.caption("아래 4개 항목을 모두 확인해야 다음 단계로 진행할 수 있습니다. 여기서는 판정만 합니다 — 내용을 직접 고치지 않습니다.")

    with st.expander(f"① 계산 대상 기간이 의도한 기간인가 — {period_text}", expanded=False):
        st.caption("1단계에서 올린 파일의 미리보기입니다. 의도한 기간의 데이터가 맞는지 대조하세요.")
        if st.session_state.df is not None:
            st.dataframe(st.session_state.df.head())
    st.checkbox(f"계산 대상 기간({period_text})이 의도한 기간인지 확인했습니다", key="step5_chk_period")

    with st.expander(f"② 경고 항목을 확인했는가 — {len(warn_rows)}건", expanded=False):
        if warn_rows:
            for r in warn_rows:
                st.markdown(f"- `{r['대상지표']}` {r['상세']}")
        else:
            st.caption("경고 항목 없음")
    st.checkbox(f"경고 항목 {len(warn_rows)}건을 확인했습니다", key="step5_chk_warnings")

    with st.expander(f"③ 부분 갱신 지표의 한계를 이해했는가 — {partial_summary}", expanded=False):
        if partial_items:
            for r in partial_items:
                st.markdown(f"- `{r['metric_id']}` {r['지표명']}")
            st.caption(f"{partial_summary}은(는) 이번 업로드에 포함되지 않아 이전 상태 그대로 계산에 쓰였습니다.")
        else:
            st.caption("부분 갱신 지표 없음")
    st.checkbox("부분 갱신 지표의 한계(다른 원천은 이전 상태)를 이해했습니다", key="step5_chk_partial")

    with st.expander(f"④ 자동 검증하지 않은 항목을 인지했는가 — {', '.join(not_validated)}", expanded=False):
        st.markdown(_build_not_validated_html(not_validated), unsafe_allow_html=True)
    st.checkbox("자동 검증하지 않은 항목을 인지했습니다", key="step5_chk_auto")

    checks = {key: bool(st.session_state.get(key, False)) for key, _ in _STEP5_CHECKS}
    all_checked = all(checks.values())

    st.divider()
    if not all_checked:
        st.caption(f"확인 {sum(checks.values())}/4 — 모든 항목을 체크해야 진행할 수 있습니다.")

    if st.button("확인 완료, 리포트 생성 단계로", disabled=not all_checked, type="primary", key="confirm_step5_btn"):
        _confirm_step5(checks, scoped)
        st.rerun()


def _confirm_step5(checks: dict[str, bool], scoped: dict) -> None:
    """게이트 2 확정: run_log.json에 확인 시각·체크항목·검증 요약을 덧붙이고
    session_state를 갱신한다. 2단계 게이트(_confirm_step2)와 같은 이유로 시점과
    대상을 기록한다 — 나중에 "누가 언제 무엇을 승인했는지"를 추적할 수 있어야
    한다(CLAUDE.md 5-5절 재현성).
    """
    confirmed_at = datetime.now().isoformat(timespec="seconds")
    checked_items = [label for key, label in _STEP5_CHECKS if checks.get(key)]
    검증_요약 = {"차단수": scoped["차단수"], "경고수": scoped["경고수"]}

    run_dir = st.session_state.run_dir
    if run_dir:
        run_log_path = Path(run_dir) / "run_log.json"
        run_log = json.loads(run_log_path.read_text(encoding="utf-8")) if run_log_path.exists() else {}
        run_log["확인_완료_시각"] = confirmed_at
        run_log["확인한_체크항목"] = checked_items
        run_log["검증_요약"] = 검증_요약
        run_log_path.write_text(json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8")

    st.session_state.step5_confirmed = True
    st.session_state.step5_confirmed_info = {
        "확인_완료_시각": confirmed_at,
        "확인한_체크항목": checked_items,
        "검증_요약": 검증_요약,
    }


def _render_step5_confirmed() -> None:
    """5단계 확정 후 화면: 확인 기록 요약 + 되돌리기(확인 취소) 버튼.

    취소하면 run_log.json에서 확인 관련 필드를 지운다 — 파일에 "확인 완료"
    기록이 남아 있는데 세션은 취소된 상태로 어긋나면 재현성 기록이 거짓말을
    하게 된다. 취소 후에는 6단계 이후가 다시 "대기"로 잠긴다(호출부의 상태
    계산이 step5_confirmed를 참조하므로 자동으로 잠긴다).
    """
    info = st.session_state.step5_confirmed_info or {}
    st.success(f"확인 완료됨 — {info.get('확인_완료_시각', '')}")

    검증_요약 = info.get("검증_요약", {})
    c1, c2 = st.columns(2)
    c1.metric("확인 시점 차단", f"{검증_요약.get('차단수', 0)}건")
    c2.metric("확인 시점 경고", f"{검증_요약.get('경고수', 0)}건")

    st.caption("확인한 항목: " + ", ".join(info.get("확인한_체크항목", [])))

    if st.button("확인 취소", key="cancel_step5_btn"):
        st.session_state.step5_confirmed = False
        st.session_state.step5_confirmed_info = None
        st.session_state.report_md = None
        st.session_state.report_merge_status = None
        for key, _ in _STEP5_CHECKS:
            st.session_state.pop(key, None)

        run_dir = st.session_state.run_dir
        if run_dir:
            run_log_path = Path(run_dir) / "run_log.json"
            if run_log_path.exists():
                run_log = json.loads(run_log_path.read_text(encoding="utf-8"))
                run_log.pop("확인_완료_시각", None)
                run_log.pop("확인한_체크항목", None)
                run_log.pop("검증_요약", None)
                run_log_path.write_text(json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8")
        st.rerun()


# ── 6단계: 리포트 생성 ───────────────────────────────────────────

def _read_run_log() -> dict:
    run_dir = st.session_state.run_dir
    if not run_dir:
        return {}
    run_log_path = Path(run_dir) / "run_log.json"
    if not run_log_path.exists():
        return {}
    return json.loads(run_log_path.read_text(encoding="utf-8"))


def _build_run_context_for_report(metrics_catalog: dict | None, schema_catalog: dict | None, insights_catalog: dict | None) -> dict:
    info = st.session_state.step2_confirmed_info or {}
    return {
        "파일명": st.session_state.filename,
        "판정_테이블": info.get("판정_테이블"),
        "기간": info.get("기간"),
        "행수": info.get("행수"),
        "metrics": st.session_state.calc_result,
        "comparison": st.session_state.comparison_result,
        "validation": st.session_state.validation_result,
        "metrics_catalog": metrics_catalog or {},
        "schema_catalog": schema_catalog or {},
        "insights_catalog": insights_catalog or {},
        "run_log": _read_run_log(),
        "생성일시": datetime.now().isoformat(timespec="seconds"),
    }


def _generate_and_save_report(metrics_catalog: dict | None, schema_catalog: dict | None, insights_catalog: dict | None) -> None:
    """report.build_report()를 부르고 결과를 run_dir/report.md와 세션에 남긴다.

    "리포트 생성" 버튼과 "사람 작성분 편집"의 저장 버튼이 똑같이 이 함수를
    쓴다 — 저장 직후 "리포트를 자동 재생성"하는 것도 결국 같은 조립을 한
    번 더 도는 것뿐이라, 로직을 하나로 모아 둘이 갈라지지 않게 한다.
    """
    run_context = _build_run_context_for_report(metrics_catalog, schema_catalog, insights_catalog)
    result = report.build_report(run_context)

    run_dir = st.session_state.run_dir
    if run_dir:
        (Path(run_dir) / "report.md").write_text(result["markdown"], encoding="utf-8")

    st.session_state.report_md = result["markdown"]
    st.session_state.report_merge_status = {
        "치환된_장": result["치환된_장"],
        "남은_장": result["남은_장"],
        "경고": result["경고"],
    }


def render_step6(metrics_catalog: dict | None, schema_catalog: dict | None, insights_catalog: dict | None) -> None:
    """6단계 — 리포트 생성. 5단계가 확정된 뒤에만 호출된다(호출부에서 막는다).

    6단계는 승인 게이트가 아니다(CLAUDE.md 8절: 게이트는 2·5·8단계뿐) — 그래서
    "생성" 버튼을 누르면 바로 만들고, 판정(진행/중단)을 묻지 않는다. 생성된
    마크다운은 run_dir/report.md로 저장하고 세션에도 남겨, 재실행 없이 다시
    렌더링할 수 있게 한다.
    """
    with st.expander("사람 작성분 편집", expanded=False):
        run_context_for_period = _build_run_context_for_report(metrics_catalog, schema_catalog, insights_catalog)
        period = report._canonical_period(run_context_for_period)

        if not config.MANUAL_SECTIONS_PATH.exists():
            # 파일이 없으면 load_manual이 템플릿을 만들어 준다 — 편집창에
            # 빈 문자열 대신 그 템플릿을 띄우기 위해 한 번 불러온다.
            manual_sections.load_manual(period)

        current_text = config.MANUAL_SECTIONS_PATH.read_text(encoding="utf-8")
        edited = st.text_area("manual/sections.md", value=current_text, height=400, key="manual_edit_area")
        st.caption("저장하면 프론트매터의 작성일·대상기간이 지금 값으로 갱신되고, 리포트가 자동으로 다시 생성됩니다.")

        if st.button("저장", key="save_manual_btn"):
            manual_sections.save_manual(edited, period)
            _generate_and_save_report(metrics_catalog, schema_catalog, insights_catalog)
            st.rerun()

    if st.session_state.report_md is None:
        if st.button("리포트 생성", type="primary", key="generate_report_btn"):
            _generate_and_save_report(metrics_catalog, schema_catalog, insights_catalog)
            st.rerun()
        return

    st.success(f"리포트 생성됨 — `{st.session_state.run_dir}/report.md`")

    col_dl1, col_dl2 = st.columns(2)
    col_dl1.download_button(
        "report.md 다운로드",
        data=st.session_state.report_md.encode("utf-8"),
        file_name="report.md",
        mime="text/markdown",
        key="download_report_md_btn",
    )

    # PDF는 다운로드 버튼을 누르기 전에도 미리 만들어 run_dir에 저장해 둔다 —
    # "기존 실행 불러오기"·이메일 초안 첨부 목록이 report.pdf를 찾을 수 있으려면
    # 버튼 클릭 여부와 무관하게 파일이 실제로 있어야 한다(run_pipeline.py가
    # CLI에서 항상 report.pdf를 만드는 것과 같은 이유 — 화면·CLI 산출물이
    # 갈라지면 안 된다).
    try:
        pdf_bytes = report.build_pdf(st.session_state.report_md)
        run_dir = st.session_state.run_dir
        if run_dir:
            (Path(run_dir) / "report.pdf").write_bytes(pdf_bytes)
        col_dl2.download_button(
            "report.pdf 다운로드",
            data=pdf_bytes,
            file_name="report.pdf",
            mime="application/pdf",
            key="download_report_pdf_btn",
        )
    except FileNotFoundError as e:
        col_dl2.caption(f"PDF 다운로드 불가 — {e}")

    merge_status = st.session_state.report_merge_status or {}
    치환된_장 = merge_status.get("치환된_장") or []
    남은_장 = merge_status.get("남은_장") or []
    경고 = merge_status.get("경고") or []

    if 치환된_장:
        장_text = ", ".join(f"{n}장" for n in 치환된_장)
        st.markdown(common.status_badge(f"병합된 장: {장_text}", "통과"), unsafe_allow_html=True)
    if 남은_장:
        장_text = ", ".join(f"{n}장" for n in 남은_장)
        st.markdown(common.status_badge(f"미작성 장: {장_text}", "경고"), unsafe_allow_html=True)
    for w in 경고:
        st.markdown(common.status_badge(w, "경고"), unsafe_allow_html=True)

    st.markdown(st.session_state.report_md)


# ── 7단계: 이메일 초안 생성 ───────────────────────────────────────

def _save_email_draft(run_dir: str | None, result: dict) -> None:
    """이메일 초안(HTML·텍스트·메타)을 run_dir에 저장한다. run_pipeline.py(CLI)가
    쓰는 파일명(email_draft.html/.txt/.json)과 맞춰야 "기존 실행 불러오기"가
    화면·CLI 어느 쪽이 만든 초안이든 같은 방식으로 읽을 수 있다.
    """
    if not run_dir:
        return
    run_path = Path(run_dir)
    run_path.joinpath("email_draft.html").write_text(result["body_html"], encoding="utf-8")
    run_path.joinpath("email_draft.txt").write_text(result["body_text"], encoding="utf-8")
    meta = {k: v for k, v in result.items() if k not in ("body_html", "body_text")}
    run_path.joinpath("email_draft.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def render_step7(metrics_catalog: dict | None, schema_catalog: dict | None, insights_catalog: dict | None) -> None:
    """7단계 — 이메일 초안 생성. 6단계 리포트가 있어야 호출된다(호출부에서 막는다).

    CLI(run_pipeline.py)가 이미 만들어 둔 초안을 "기존 실행 불러오기"로 읽어온
    경우 session_state.email_draft가 이미 채워져 있으므로 그대로 보여준다.
    "다시 생성" 버튼은 pipeline/email_draft.build_email()을 다시 불러 화면에서도
    같은 로직으로 만들 수 있게 한다 — 초안은 8단계 확정 전까지 언제든 다시
    만들 수 있다(승인 자체만 되돌릴 수 없다, CLAUDE.md 2절).
    """
    email = st.session_state.email_draft

    if email is None:
        st.caption("이메일 초안은 리포트(6단계) 내용을 바탕으로 제목·수신자·본문·첨부 목록만 만듭니다. 실제 발송은 하지 않습니다.")
        if st.button("이메일 초안 생성", type="primary", key="generate_email_btn"):
            run_context = _build_run_context_for_report(metrics_catalog, schema_catalog, insights_catalog)
            run_context["run_dir"] = st.session_state.run_dir
            merge_status = st.session_state.report_merge_status or {}
            report_result = {"남은_장": merge_status.get("남은_장", [])}
            result = email_draft.build_email(run_context, st.session_state.report_md, report_result)
            _save_email_draft(st.session_state.run_dir, result)
            st.session_state.email_draft = result
            st.rerun()
        return

    st.success(f"이메일 초안 준비됨 — 제목: {email['subject']}")
    st.markdown(f"**수신:** {', '.join(email['to'])}  \n**발신:** {email['from']}")

    st.subheader("첨부 (실제 첨부 아님 — 파일명·경로·크기만)")
    if email.get("attachments"):
        for a in email["attachments"]:
            st.caption(f"- {a['filename']} ({a['size']:,} bytes)")
    else:
        st.caption("첨부 없음")

    with st.expander("본문 미리보기 (HTML)", expanded=True):
        st.iframe(email["body_html"], height=500)

    with st.expander("본문 (텍스트, HTML 미지원 클라이언트용)", expanded=False):
        st.text(email["body_text"])

    if st.button("이메일 초안 다시 생성", key="regenerate_email_btn"):
        st.session_state.email_draft = None
        st.rerun()


# ── 8단계: 발송 확정 ─────────────────────────────────────────────

def render_step8() -> None:
    """8단계 — 발송 확정. CLAUDE.md 5-3절: 여기서 하는 일은 최종 파일을 확정
    저장하는 것뿐이다 — 메일 서버에 연결하지 않는다(SMTP는 8주차 범위).

    확정 표시는 run_dir/APPROVED.json 파일 하나로 남긴다. 이 파일의 존재
    여부가 곧 "확정 완료된 실행"의 판정 기준이다("기존 실행 불러오기"도 같은
    파일을 본다) — 별도 DB나 세션에만 남기면 CLI로 만든 run은 화면을 새로
    열 때마다 확정 여부를 알 수 없게 된다.
    """
    run_dir = st.session_state.run_dir
    approved_path = Path(run_dir) / "APPROVED.json" if run_dir else None

    if st.session_state.approved:
        info = st.session_state.approved_info or {}
        st.success(f"확정 완료됨 — {info.get('확정_시각', '확인 불가')}")
        st.caption(f"확정 대상 run 폴더: {info.get('run_dir', run_dir)}")
        if info.get("이메일_제목"):
            st.caption(f"확정된 이메일 제목: {info['이메일_제목']}")
        return

    st.caption(
        "발송 확정은 최종 파일을 확정 저장하는 것입니다. 실제 이메일 발송(SMTP)은 "
        "이 범위에 포함되지 않습니다(8주차에 구현)."
    )
    if st.button("발송 확정", type="primary", key="approve_btn"):
        confirmed_at = datetime.now().isoformat(timespec="seconds")
        approved_info = {
            "확정_시각": confirmed_at,
            "run_dir": str(run_dir) if run_dir else None,
            "파일명": st.session_state.filename,
            "이메일_제목": (st.session_state.email_draft or {}).get("subject"),
        }
        if approved_path:
            approved_path.write_text(json.dumps(approved_info, ensure_ascii=False, indent=2), encoding="utf-8")
        st.session_state.approved = True
        st.session_state.approved_info = approved_info
        st.rerun()


# ── 사이드바: 기존 실행 불러오기 ───────────────────────────────────

def _list_run_dirs() -> list[Path]:
    """outputs/의 run_* 폴더 중 run_log.json이 있는 것만, 최신 순으로 돌려준다.
    run_log.json이 없는 폴더는 이 스크립트나 화면이 만든 정상 실행이 아니므로
    (예: 수동으로 만든 빈 폴더) 목록에서 제외한다.
    """
    if not config.OUTPUTS_DIR.is_dir():
        return []
    dirs = [
        d for d in config.OUTPUTS_DIR.iterdir()
        if d.is_dir() and d.name.startswith("run_") and (d / "run_log.json").exists()
    ]
    return sorted(dirs, key=lambda d: d.name, reverse=True)


def _load_existing_run(run_dir: Path) -> None:
    """CLI(run_pipeline.py) 또는 이전 화면 세션이 만든 run 폴더를 읽어, 그 폴더
    안에 실제로 존재하는 산출물만큼 세션 상태를 복원한다.

    5단계(내용·검증 결과 확인) 확정 여부는 run_log.json에 "확인_완료_시각"이
    실제로 있을 때만 복원한다 — CLI 실행(run_pipeline.py)은 이 필드를 남기지
    않는다(5단계는 사람이 화면에서 직접 판단하는 게이트라 CLI에는 화면 자체가
    없기 때문이다). 그래서 CLI가 만든 run을 불러오면 1~3·6·7단계는 완료 상태로
    복원되지만 5단계는 "준비됨" 상태로 남아, 사람이 화면에서 실제로 체크박스를
    눌러야 5·8단계가 진행된다 — CLAUDE.md 2절의 "승인 없이 다음 단계로
    넘어가지 않는다"를 불러오기 기능이 조용히 우회하지 않도록 하기 위해서다.
    """
    reset_downstream_state()

    run_log_path = run_dir / "run_log.json"
    run_log = json.loads(run_log_path.read_text(encoding="utf-8"))

    filename = run_log.get("파일명")
    df = None
    if filename:
        original_path = run_dir / filename
        if original_path.exists():
            try:
                df = load_csv_from_path(original_path)
            except Exception as e:
                st.warning(f"원본 파일을 다시 읽지 못했습니다: {e}")

    st.session_state.filename = filename
    st.session_state.df = df
    st.session_state.run_dir = str(run_dir)
    st.session_state.loaded_run = True

    기간 = run_log.get("기간") or {}
    period_text = f"{기간.get('시작')} ~ {기간.get('종료')}" if 기간.get("시작") else "확인 불가"

    st.session_state.step2_confirmed = True
    st.session_state.step2_confirmed_info = {
        "확정_시각": run_log.get("확정_시각", "확인 불가"),
        "판정_테이블": run_log.get("판정_테이블"),
        "기간": period_text,
        "행수": run_log.get("행수"),
        "계산_대상_지표": run_log.get("계산_대상_지표", []),
        "부분_갱신_지표": run_log.get("부분_갱신_지표", []),
        # run_log.json은 "이 파일과 무관한 지표" 목록을 저장하지 않는다(화면
        # 세션도, CLI도 마찬가지) — 판정 게이트 통과에는 영향이 없는 참고용
        # 정보라 불러오기에서는 빈 목록으로 둔다.
        "무관_지표": [],
        "유효구간_확장_승인": bool((run_log.get("유효구간_확장") or {}).get("승인여부")),
    }

    metrics_path = run_dir / "metrics.csv"
    if metrics_path.exists():
        st.session_state.calc_result = pd.read_csv(metrics_path)

    comparison_path = run_dir / "comparison.csv"
    if comparison_path.exists():
        st.session_state.comparison_result = pd.read_csv(comparison_path)

    validation_path = run_dir / "validation.json"
    if validation_path.exists():
        st.session_state.validation_result = json.loads(validation_path.read_text(encoding="utf-8"))

    if "확인_완료_시각" in run_log:
        st.session_state.step5_confirmed = True
        st.session_state.step5_confirmed_info = {
            "확인_완료_시각": run_log.get("확인_완료_시각"),
            "확인한_체크항목": run_log.get("확인한_체크항목", []),
            "검증_요약": run_log.get("검증_요약", {}),
        }
        for key, label in _STEP5_CHECKS:
            st.session_state[key] = label in run_log.get("확인한_체크항목", [])

    report_path = run_dir / "report.md"
    if report_path.exists():
        st.session_state.report_md = report_path.read_text(encoding="utf-8")

    email_html_path = run_dir / "email_draft.html"
    email_text_path = run_dir / "email_draft.txt"
    email_meta_path = run_dir / "email_draft.json"
    if email_html_path.exists() and email_meta_path.exists():
        meta = json.loads(email_meta_path.read_text(encoding="utf-8"))
        st.session_state.email_draft = {
            **meta,
            "body_html": email_html_path.read_text(encoding="utf-8"),
            "body_text": email_text_path.read_text(encoding="utf-8") if email_text_path.exists() else "",
        }

    approved_path = run_dir / "APPROVED.json"
    if approved_path.exists():
        st.session_state.approved = True
        st.session_state.approved_info = json.loads(approved_path.read_text(encoding="utf-8"))


def render_load_run_sidebar() -> None:
    """사이드바의 "기존 실행 불러오기" 선택기. CLI가 밤새 만들어 둔 초안을
    다음날 화면에서 열어 5단계 확인 → 8단계 확정까지 이어가는 흐름(8주차
    예정)을 지금 미리 만들어 둔다.
    """
    st.divider()
    st.subheader("기존 실행 불러오기")

    run_dirs = _list_run_dirs()
    if not run_dirs:
        st.caption("불러올 실행이 없습니다.")
        return

    options = [d.name for d in run_dirs]
    selected_name = st.selectbox(
        "run 폴더 선택", options, index=None, placeholder="선택하세요", key="load_run_select"
    )
    if not selected_name:
        return

    selected_dir = config.OUTPUTS_DIR / selected_name
    is_approved = (selected_dir / "APPROVED.json").exists()
    if is_approved:
        st.markdown(common.status_badge("확정 완료된 실행", "통과"), unsafe_allow_html=True)

    if st.button("이 실행 불러오기", key="load_run_btn"):
        _load_existing_run(selected_dir)
        st.rerun()


def _not_ok(reason: str, table_result: dict | None = None, table_name: str | None = None) -> dict:
    return {
        "ok": False,
        "reason": reason,
        "table_result": table_result,
        "table_name": table_name,
        "prof": None,
        "period": None,
        "metric_results": None,
        "relevant": [],
        "irrelevant": [],
        "computable": [],
    }


def render_step2(df: pd.DataFrame, schema_catalog: dict | None, metrics_catalog: dict | None) -> dict:
    """2단계: 스키마 판정 → Profile → 지표 판정을 순서대로 그리고, 결과를 dict로 돌려준다.

    반환값은 바로 아래 승인 게이트(render_step2_gate)가 그대로 쓴다 — 게이트가 같은 계산을
    다시 하지 않고, 화면에 그린 것과 정확히 같은 값을 요약·기록하게 하기 위해서다.

    CLAUDE.md 5-1절에 따라, 테이블 판정이 실패하면(판정_가능=False) 여기서 멈추고
    이후(Profile·지표 판정·요약)는 계산하지 않는다 — 어느 테이블인지도 모르는 채로
    지표를 계산 대상으로 나열하는 건 추측해서 통과시키는 것과 같다. 이때도 ok=False인
    결과 dict는 반드시 반환해서, 게이트가 "판정 불가"를 보여주고 확정 버튼을 잠글 수 있게 한다.
    """
    if schema_catalog is None or metrics_catalog is None:
        st.warning("카탈로그가 없어 2단계를 진행할 수 없습니다. 사이드바의 안내를 참고하세요.")
        return _not_ok("카탈로그가 없어 판정할 수 없습니다.")

    # 1) 테이블 판정
    st.subheader("테이블 판정")
    table_result = profile.judge_table(df, schema_catalog)
    table_name = table_result["테이블명"]
    ok = table_result["판정_가능"]

    match_badge = common.status_badge(f"일치율 {table_result['일치율']:.0%}", "통과" if ok else "차단")
    st.markdown(f"판정된 테이블: **`{table_name or '없음'}`** &nbsp; {match_badge}", unsafe_allow_html=True)

    if table_result["누락_컬럼"]:
        st.markdown(
            common.status_badge(f"누락 컬럼 {len(table_result['누락_컬럼'])}개", "경고"),
            unsafe_allow_html=True,
        )
        st.caption("누락: " + ", ".join(table_result["누락_컬럼"]))

    if table_result["추가_컬럼"]:
        st.markdown(
            common.status_badge(f"카탈로그에 없는 컬럼 {len(table_result['추가_컬럼'])}개", "데이터없음"),
            unsafe_allow_html=True,
        )
        st.caption("추가: " + ", ".join(table_result["추가_컬럼"]))

    if not ok:
        st.error("스키마가 카탈로그의 어느 테이블과도 충분히 맞지 않아 이후 단계를 진행하지 않습니다.")
        missing_n = len(table_result["누락_컬럼"])
        return _not_ok(
            f"테이블 미확정 — 판정된 후보 '{table_name}'의 일치율이 기준({config.MIN_SCHEMA_MATCH:.0%}) 미만이거나 "
            f"필수 컬럼 {missing_n}개가 누락됨.",
            table_result=table_result,
            table_name=table_name,
        )

    # 2) Profile 결과
    st.subheader("Profile 결과")
    table_info = schema_catalog.get(table_name)
    prof = profile.profile_data(df, table_info)
    expected_col_count = len(table_info.get("컬럼", [])) if table_info else None

    summary_rows: list[tuple[str, str, str]] = []

    summary_rows.append(("행수", str(prof["행수"]), "통과" if prof["행수"] > 0 else "경고"))

    col_status = "통과" if expected_col_count is None or prof["컬럼_수"] == expected_col_count else "경고"
    summary_rows.append(("컬럼 수", str(prof["컬럼_수"]), col_status))

    if prof["기간_컬럼"]:
        period_text = "; ".join(f"{c['컬럼']}: {c['최소']} ~ {c['최대']}" for c in prof["기간_컬럼"])
        summary_rows.append(("기간", period_text, "통과"))
    else:
        summary_rows.append(("기간", "기간 컬럼을 찾지 못함", "경고"))

    if prof["결측"]:
        missing_text = ", ".join(f"{col} {n}개" for col, n in prof["결측"].items())
        summary_rows.append(("결측", missing_text, "경고"))
    else:
        summary_rows.append(("결측", "없음", "통과"))

    if prof["그레인_후보"]:
        unique_candidates = [c for c in prof["그레인_후보"] if c["유일함"]]
        if unique_candidates:
            grain_text = "; ".join("+".join(c["키_후보"]) for c in unique_candidates)
            summary_rows.append(("그레인 중복", f"유일한 후보: {grain_text}", "통과"))
        else:
            dup_text = "; ".join(f"{'+'.join(c['키_후보'])}({c['중복_행수']}건 중복)" for c in prof["그레인_후보"])
            summary_rows.append(("그레인 중복", dup_text, "경고"))
    else:
        summary_rows.append(("그레인 중복", "키 후보를 찾지 못함", "경고"))

    for label, detail, status in summary_rows:
        c1, c2, c3 = st.columns([2, 5, 2])
        c1.markdown(f"**{label}**")
        c2.write(detail)
        c3.markdown(common.status_badge(status, status), unsafe_allow_html=True)

    # 3) 지표 판정
    st.subheader("지표 판정")

    period = None
    if prof["기간_컬럼"]:
        primary = next((c for c in prof["기간_컬럼"] if c["컬럼"] == "year_month"), prof["기간_컬럼"][0])
        period = (primary["최소"], primary["최대"])

    metric_results = profile.judge_metrics(table_name, period, metrics_catalog, missing_columns=table_result["누락_컬럼"])
    relevant = [r for r in metric_results if r["상태"] != "이 파일과 무관"]
    irrelevant = [r for r in metric_results if r["상태"] == "이 파일과 무관"]
    # 판정_가능이지만 일치율이 기준을 넘어 넘어온 경우(일부 컬럼만 누락)에도, 그 컬럼을
    # 직접 쓰는 지표는 "판정 불가"로 걸러진다 — judge_metrics가 missing_columns를 보고 매김.
    computable = [r for r in relevant if r["상태"] != "판정 불가"]

    st.markdown(_build_metric_table_html(relevant, table_name), unsafe_allow_html=True)

    with st.expander(f"이 파일과 무관한 지표 ({len(irrelevant)}종)", expanded=False):
        st.markdown(_build_metric_table_html(irrelevant, table_name), unsafe_allow_html=True)

    # 4) 요약 한 줄
    n_expand_needed = sum(1 for r in relevant if r["상태"] == "유효구간 확장 필요")
    n_impossible = len(relevant) - len(computable)
    st.markdown(
        f"**계산 대상 {len(relevant)}종 (그중 유효구간 확장 필요 {n_expand_needed}종, 계산불가 {n_impossible}종), "
        f"무관 {len(irrelevant)}종**"
    )

    return {
        "ok": True,
        "reason": None,
        "table_result": table_result,
        "table_name": table_name,
        "prof": prof,
        "period": period,
        "metric_results": metric_results,
        "relevant": relevant,
        "irrelevant": irrelevant,
        "computable": computable,
    }


def _format_period(period: tuple[str, str] | None) -> str:
    return f"{period[0]} ~ {period[1]}" if period else "확인 불가"


def _new_run_dir() -> Path:
    """outputs/run_YYYYMMDD_HHMM/ 을 만든다. 같은 분에 두 번 확정해도 기존 run을
    덮어쓰지 않도록(9절: 실행 기록은 남긴다) 이름이 겹치면 숫자를 붙여 피한다.
    """
    now = datetime.now()
    base_name = f"run_{now:%Y%m%d_%H%M}"
    run_dir = config.OUTPUTS_DIR / base_name
    suffix = 2
    while run_dir.exists():
        run_dir = config.OUTPUTS_DIR / f"{base_name}_{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)
    return run_dir


def _run_calculation_and_save(
    run_dir: Path,
    df: pd.DataFrame,
    table_name: str,
    period: tuple[str, str],
    metrics_catalog: dict,
    override: bool,
) -> None:
    """게이트 확정 직후 자동으로 스테이징 적재 → 지표 계산까지 실행하고 결과를 저장한다.

    실패를 두 층위로 나눈다.
    - BigQuery 연결·인증 자체가 안 되거나 스테이징 적재가 실패하면(치명적) 여기서 멈추고
      session_state.calc_error에 원인을 남긴다 — 원천 데이터를 못 믿는 상태이므로 어떤
      지표도 보여주지 않는다.
    - 개별 지표 계산 오류는 pipeline/calculate.py가 이미 그 지표만 "계산오류"로 표시하고
      나머지는 계속 진행하므로, 여기서는 따로 잡지 않는다(전체를 중단시키지 않는다).

    metrics_to_run은 metrics_catalog 전체를 넘긴다 — calculate.py의 문서화된 안전한
    사용법이다: 파생 지표가 재귀로 의존하는 기초 지표(예: arpu가 필요로 하는
    active_customers_contract)는 그 자체로는 "계산 대상"(관련)이 아닐 수 있어서,
    일부만 넘기면 의존 지표를 못 찾아 계산오류가 난다.
    """
    st.session_state.calc_result = None
    st.session_state.calc_error = None

    with st.status("계산 준비 중...", expanded=True) as status:
        try:
            client = calculate.get_bq_client()
        except _AUTH_ERRORS as e:
            status.update(label="BigQuery 인증 실패", state="error")
            st.session_state.calc_error = {"kind": "auth", "message": str(e)}
            return
        except Exception as e:
            status.update(label="BigQuery 연결 실패", state="error")
            st.session_state.calc_error = {"kind": "generic", "message": str(e)}
            return

        st.write("스테이징 적재 중...")
        try:
            calculate.load_staging(df, table_name, client)
        except _AUTH_ERRORS as e:
            status.update(label="BigQuery 인증 실패", state="error")
            st.session_state.calc_error = {"kind": "auth", "message": str(e)}
            return
        except Exception as e:
            status.update(label="스테이징 적재 실패", state="error")
            st.session_state.calc_error = {"kind": "staging", "message": str(e)}
            return

        st.write("지표 계산 중...")
        staging_map = {table_name: f"{config.STAGING_PREFIX}{table_name}"}
        metrics_to_run = [m for k, m in metrics_catalog.items() if k != "_meta"]
        sql_log: dict[tuple[str, str], list[str]] = {}
        try:
            result_df = calculate.calculate(metrics_to_run, period, staging_map, client, override, sql_log=sql_log)
        except _AUTH_ERRORS as e:
            status.update(label="BigQuery 인증 실패", state="error")
            st.session_state.calc_error = {"kind": "auth", "message": str(e)}
            return
        except Exception as e:
            status.update(label="지표 계산 실패", state="error")
            st.session_state.calc_error = {"kind": "generic", "message": str(e)}
            return

        result_df.to_csv(run_dir / "metrics.csv", index=False, encoding="utf-8-sig")
        st.session_state.calc_result = result_df
        st.session_state.calc_sql_log = sql_log
        status.update(label="계산 완료", state="complete")


def _run_comparison_and_save(run_dir: Path, calc_result: pd.DataFrame, metric_ids: list[str]) -> None:
    """계산이 끝난 직후 자동으로 전월과 비교하고 결과를 저장한다.

    당월 값은 방금 만든 calc_result를 그대로 쓴다 — 다시 계산하지 않는다.
    전월만 pipeline/compare.py의 calc_previous로 새로 계산한다(원본 테이블,
    override=False — 이유는 compare.py 자체의 docstring 참고).

    이건 부차적 기능이라 실패해도 2단계 자체를 막지 않는다 — 계산 결과는
    이미 확정·저장된 뒤이므로, 비교만 못 만든 채로 넘어간다.
    """
    st.session_state.comparison_result = None
    st.session_state.comparison_error = None

    if calc_result is None or calc_result.empty or not metric_ids:
        return

    current_month = calc_result["month"].max()
    prev_month = compare.previous_month(current_month)

    with st.status(f"전월({prev_month}) 계산 중...", expanded=True) as status:
        try:
            client = calculate.get_bq_client()
            current_df = calc_result[
                (calc_result["month"] == current_month) & (calc_result["metric_id"].isin(metric_ids))
            ]
            previous_df = compare.calc_previous(metric_ids, prev_month, client)
            comparison_df = compare.compare(current_df, previous_df)
        except _AUTH_ERRORS as e:
            status.update(label="전월 비교 실패 — BigQuery 인증 실패", state="error")
            st.session_state.comparison_error = {"kind": "auth", "message": str(e)}
            return
        except Exception as e:
            status.update(label="전월 비교 실패", state="error")
            st.session_state.comparison_error = {"kind": "generic", "message": str(e)}
            return

        comparison_df.to_csv(run_dir / "comparison.csv", index=False, encoding="utf-8-sig")
        st.session_state.comparison_result = comparison_df
        status.update(label=f"전월({prev_month}) 비교 완료", state="complete")


def _run_validation_and_save(
    run_dir: Path,
    metrics_df: pd.DataFrame,
    comparison_df: pd.DataFrame | None,
    metrics_catalog: dict,
    override: bool,
) -> None:
    """전월 비교까지 끝난 직후 자동으로 3단계 기계적 검증을 실행하고 저장한다.

    metrics_df는 계산된 지표 전체(17종)를 그대로 넘긴다 — check_derived_consistency가
    분자·분모 지표의 값을 찾으려면, 화면에 안 보이는 의존 지표(예: arpu가 필요로
    하는 active_customers_contract)도 metrics_df 안에 있어야 하기 때문이다. 화면에
    "계산 대상"만 골라 보여주는 건 render_step3에서 따로 한다(_scope_validation).

    comparison_df가 없으면(전월 비교가 실패했으면) 빈 표로 대체한다 —
    check_month_over_month는 그냥 검사할 게 없을 뿐, 나머지 4개 검증은 여전히
    돌아갈 수 있다.
    """
    st.session_state.validation_result = None
    st.session_state.validation_error = None

    if metrics_df is None or metrics_df.empty:
        return

    if comparison_df is None:
        comparison_df = pd.DataFrame(
            columns=["metric_id", "지표명", "유형", "당월", "전월", "절대변화", "상대변화율", "퍼센트포인트변화", "비교상태"]
        )

    with st.status("검증 실행 중...", expanded=True) as status:
        try:
            summary = validate.validate_all(
                metrics_df, comparison_df, metrics_catalog, override, threshold=config.MOM_THRESHOLD
            )
        except Exception as e:
            status.update(label="검증 실패", state="error")
            st.session_state.validation_error = {"kind": "generic", "message": str(e)}
            return

        (run_dir / "validation.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
        st.session_state.validation_result = summary
        status.update(label=f"검증 완료 — {summary['전체판정']}", state="complete")


def _confirm_step2(uploaded_file, result: dict, metrics_catalog: dict, range_needed: bool, range_approved: bool) -> None:
    """게이트 확정 처리: run 폴더 생성 → 원본 CSV 복사 → run_log.json 저장 →
    스테이징 적재·지표 계산 자동 실행 → 세션 상태 갱신.

    파일명·행수·판정 테이블·기간·카탈로그 생성일시를 원본 CSV와 함께 남기는 이유는
    재현성(CLAUDE.md 5-5절) 때문이다 — 나중에 "이 리포트가 정확히 무엇으로 계산됐는지"를
    코드나 카탈로그가 바뀐 뒤에도 추적할 수 있어야 한다.
    """
    confirmed_at = datetime.now().isoformat(timespec="seconds")
    run_dir = _new_run_dir()

    (run_dir / st.session_state.filename).write_bytes(uploaded_file.getvalue())

    # computable(계산 가능한 지표)만 "계산 대상"으로 기록·계산한다. 필수 컬럼이 없어
    # "판정 불가"로 걸러진 지표는 애초에 계산을 시도하지 않는다 — 게이트에서 이미
    # "일부만 계산" 동의를 받았으므로, 제외된 지표는 run_log에 별도로 남겨 왜
    # 빠졌는지 나중에도 추적할 수 있게 한다.
    computable = result["computable"]
    impossible = [r for r in result["relevant"] if r["상태"] == "판정 불가"]
    target_metrics = [{"metric_id": r["metric_id"], "지표명": r["지표명"], "상태": r["상태"]} for r in computable]
    excluded_metrics = [{"metric_id": r["metric_id"], "지표명": r["지표명"], "이유": r["이유"]} for r in impossible]
    partial_metrics = [
        {"metric_id": r["metric_id"], "지표명": r["지표명"], "원천": r["원천"]}
        for r in computable
        if r["부분갱신여부"]
    ]
    irrelevant_metrics = [
        {"metric_id": r["metric_id"], "지표명": r["지표명"], "이유": r["이유"]} for r in result["irrelevant"]
    ]

    period = result["period"]
    run_log = {
        "파일명": st.session_state.filename,
        "행수": result["prof"]["행수"],
        "판정_테이블": result["table_result"]["테이블명"],
        "기간": {"시작": period[0], "종료": period[1]} if period else None,
        "카탈로그_생성일시": (metrics_catalog or {}).get("_meta", {}).get("생성일시"),
        "계산_대상_지표": target_metrics,
        "계산불가_지표": excluded_metrics,
        "유효구간_확장": {
            "필요여부": range_needed,
            "승인여부": range_approved if range_needed else None,
            "승인시각": confirmed_at if (range_needed and range_approved) else None,
        },
        "부분_갱신_지표": partial_metrics,
        "확정_시각": confirmed_at,
    }
    (run_dir / "run_log.json").write_text(json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8")

    _run_calculation_and_save(
        run_dir,
        st.session_state.df,
        result["table_name"],
        period,
        metrics_catalog,
        override=range_needed,
    )

    if st.session_state.calc_error is None and st.session_state.calc_result is not None:
        _run_comparison_and_save(run_dir, st.session_state.calc_result, [m["metric_id"] for m in target_metrics])
        _run_validation_and_save(
            run_dir,
            st.session_state.calc_result,
            st.session_state.comparison_result,
            metrics_catalog,
            override=range_needed,
        )

    st.session_state.run_dir = str(run_dir)
    st.session_state.step2_confirmed = True
    st.session_state.step2_confirmed_info = {
        "확정_시각": confirmed_at,
        "판정_테이블": run_log["판정_테이블"],
        "기간": _format_period(period),
        "행수": run_log["행수"],
        "계산_대상_지표": target_metrics,
        "부분_갱신_지표": partial_metrics,
        "무관_지표": irrelevant_metrics,
        "유효구간_확장_승인": range_needed,
    }


def render_step2_gate(uploaded_file, result: dict, metrics_catalog: dict | None) -> None:
    """CLAUDE.md 2절의 첫 승인 게이트 — "지표 확인 후 확정".

    승인은 진행/중단 판정만 한다(내용을 고치지 않는다). 유효구간 확장은 위키 정의서를
    바꾸지 않는 이번 실행 한정 예외이므로, 체크박스로 매번 명시적으로 승인받고 그
    사실을 run_log에 남긴다 — 승인 없이 조용히 유효구간을 넘겨 계산하지 않는다.
    """
    st.divider()
    st.subheader("확정 전 요약")

    if st.session_state.step2_confirmed:
        info = st.session_state.step2_confirmed_info
        st.success(f"확정됨 — {info['확정_시각']} · run 폴더: `{st.session_state.run_dir}`")
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("판정 테이블", info["판정_테이블"])
        c2.metric("기간", info["기간"])
        c3.metric("행 수", info["행수"])
        c4.metric("계산 대상", f"{len(info['계산_대상_지표'])}종")

        calc_error = st.session_state.calc_error
        calc_result = st.session_state.calc_result

        if calc_error is not None:
            if calc_error["kind"] == "auth":
                st.error(f"BigQuery 인증에 실패해 계산을 진행하지 못했습니다.\n\n{calc_error['message']}")
                st.caption("아래 명령으로 로컬 인증을 갱신한 뒤 다시 확정하세요.")
                st.code("gcloud auth application-default login", language="bash")
            elif calc_error["kind"] == "staging":
                st.error(f"스테이징 적재에 실패해 계산을 진행하지 못했습니다.\n\n{calc_error['message']}")
            else:
                st.error(f"지표 계산 중 오류가 발생했습니다.\n\n{calc_error['message']}")
        elif calc_result is not None:
            # computable만 보여준다 — "판정 불가"(필수 컬럼 없음)로 걸러진 지표는 애초에
            # 계산을 시도하지 않았으므로(_confirm_step2), 여기 다시 나타나 "계산오류"로
            # 헷갈리게 만들 일이 없다.
            computable_ids = {r["metric_id"] for r in result["computable"]}
            display_df = calc_result[calc_result["metric_id"].isin(computable_ids)]

            n_ok = int((display_df["status"] == "OK").sum())
            n_extended = int((display_df["status"] == "구간확장").sum())
            n_error = int((display_df["status"] == "계산오류").sum())

            st.subheader("계산 결과 요약")
            s1, s2, s3 = st.columns(3)
            s1.metric("계산 성공", f"{n_ok}종")
            s2.metric("구간확장", f"{n_extended}종")
            s3.metric("오류", f"{n_error}종")

            st.subheader("계산 결과")
            st.markdown(_build_calc_result_table_html(display_df, metrics_catalog or {}), unsafe_allow_html=True)
            _render_sql_section(display_df, st.session_state.calc_sql_log)

            comparison_error = st.session_state.comparison_error
            comparison_result = st.session_state.comparison_result
            if comparison_error is not None:
                st.warning(f"전월 비교를 만들지 못했습니다: {comparison_error['message']}")
            elif comparison_result is not None and not comparison_result.empty:
                st.subheader("전월 대비")
                st.markdown(
                    _build_comparison_table_html(comparison_result, metrics_catalog or {}), unsafe_allow_html=True
                )

        if st.button("확정 취소", key="cancel_step2_btn"):
            st.session_state.step2_confirmed = False
            st.session_state.calc_result = None
            st.session_state.calc_error = None
            st.session_state.calc_sql_log = None
            st.session_state.comparison_result = None
            st.session_state.comparison_error = None
            st.session_state.step5_confirmed = False
            st.session_state.step5_confirmed_info = None
            st.session_state.report_md = None
            st.session_state.report_merge_status = None
            for key, _ in _STEP5_CHECKS:
                st.session_state.pop(key, None)
            st.rerun()
        return

    if not result["ok"]:
        st.markdown(common.status_badge("판정 불가", "차단"), unsafe_allow_html=True)
        st.caption(result["reason"])
        st.button("이 판정으로 계산 진행", disabled=True, key="confirm_step2_btn_disabled")
        return

    table_result = result["table_result"]
    prof = result["prof"]
    period = result["period"]
    relevant = result["relevant"]
    computable = result["computable"]

    n_expand_needed = sum(1 for r in relevant if r["상태"] == "유효구간 확장 필요")
    n_partial = sum(1 for r in computable if r["부분갱신여부"])
    n_impossible = len(relevant) - len(computable)
    catalog_generated_at = (metrics_catalog or {}).get("_meta", {}).get("생성일시", "알 수 없음")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("대상 파일", st.session_state.filename)
    c2.metric("판정 테이블", table_result["테이블명"])
    c3.metric("기간", _format_period(period))
    c4.metric("행 수", prof["행수"])

    c5, c6, c7 = st.columns(3)
    c5.metric("계산 대상 지표", f"{len(computable)}종", delta=f"-{n_impossible}종 계산불가" if n_impossible else None)
    c6.metric("유효구간 확장 필요", f"{n_expand_needed}종")
    c7.metric("부분 갱신", f"{n_partial}종")

    st.caption(f"사용한 카탈로그 생성일시: {catalog_generated_at}")

    # 필수 컬럼이 없어 아예 계산할 수 없는 지표가 있으면 여기서 이유를 짚어준다.
    # 전부 불가능하면 진행할 게 없으니 버튼을 잠그고, 일부만 불가능하면 "그 지표는
    # 빼고 계산 가능한 것만 진행한다"는 동의를 명시적으로 받는다 — 조용히 일부만
    # 계산해버리면 사용자가 왜 어떤 지표가 빠졌는지 모르게 된다.
    partial_calc_ack = True
    if n_impossible > 0:
        impossible = [r for r in relevant if r["상태"] == "판정 불가"]
        impossible_lines = "\n".join(f"- **{r['지표명']}** — {r['이유']}" for r in impossible)
        if computable:
            st.warning(f"계산불가 지표 {n_impossible}종:\n\n{impossible_lines}")
            partial_calc_ack = st.checkbox(
                f"계산불가 {n_impossible}종을 제외하고 일부만 계산합니다 ({len(computable)}종)",
                key="partial_calc_checkbox",
            )
        else:
            st.error(f"계산 가능한 지표가 없습니다. 필수 컬럼이 없어 전부 계산불가입니다:\n\n{impossible_lines}")

    range_approved = True
    if n_expand_needed > 0:
        range_approved = st.checkbox(
            "유효구간 확장을 승인합니다 (이번 실행에만 적용)",
            key="extend_range_checkbox",
        )
        st.caption(
            "위키 정의서의 유효구간은 바뀌지 않습니다. 이번 실행에서만 예외로 계산하며, "
            "이 사실은 리포트에 명시됩니다."
        )

    if n_partial > 0:
        partial_names = [r["지표명"] for r in computable if r["부분갱신여부"]]
        st.warning(f"부분 갱신 지표 {n_partial}종 — {', '.join(partial_names)}. 이번 업로드로 원천 테이블 일부만 갱신됩니다.")

    can_confirm = range_approved and partial_calc_ack and len(computable) > 0
    if not can_confirm:
        if not computable:
            st.caption("계산 가능한 지표가 없어 진행할 수 없습니다.")
        elif not partial_calc_ack:
            st.caption("일부만 계산하는 것에 동의해야 진행할 수 있습니다.")
        elif not range_approved:
            st.caption("유효구간 확장을 승인해야 진행할 수 있습니다.")

    if st.button("이 판정으로 계산 진행", disabled=not can_confirm, type="primary", key="confirm_step2_btn"):
        _confirm_step2(
            uploaded_file,
            result,
            metrics_catalog,
            range_needed=n_expand_needed > 0,
            range_approved=range_approved,
        )
        st.rerun()


# ── 본문: 1단계 ──────────────────────────────────────────────
#
# 사이드바의 단계 배지가 session_state.df를 참조하므로, 사이드바를 그리기 전에
# 업로드 처리를 먼저 끝내야 한다. 반대로 하면 방금 올린 파일이 이번 실행의
# 사이드바에는 반영되지 않고(스크립트가 위에서 아래로 한 번만 흐르므로)
# 다음 리런에서야 "완료"로 바뀌는 어긋남이 생긴다. 위젯 자체는 여기서 그려지는
# 위치가 곧 화면상 위치이므로(사이드바는 별도 영역이라 순서 영향이 없다),
# 시각적 순서는 그대로 유지된다.

st.title("월간 리포트 자동화")
st.header("1단계 — 데이터 파일 투입")

uploaded_file = st.file_uploader("데이터 파일 (CSV)", type=["csv"])

if uploaded_file is None:
    # loaded_run이면 "기존 실행 불러오기"로 채운 상태다 — 업로더 위젯 자체는
    # 건드리지 않았으므로 uploaded_file은 None이지만, 이걸 "파일이 제거됐다"로
    # 오인해 방금 복원한 상태를 초기화하면 안 된다.
    if st.session_state.filename is not None and not st.session_state.loaded_run:
        reset_downstream_state()
        st.session_state.filename = None
else:
    if uploaded_file.name != st.session_state.filename:
        reset_downstream_state()
        st.session_state.filename = uploaded_file.name
        try:
            st.session_state.df = load_csv(uploaded_file)
        except Exception as e:
            st.session_state.df = None
            st.error(f"파일을 읽지 못했습니다: {e}")


# ── 사이드바 ──────────────────────────────────────────────────

with st.sidebar:
    st.subheader("카탈로그")

    metrics_catalog = load_catalog(str(config.METRICS_CATALOG_PATH))
    schema_catalog = load_catalog(str(config.SCHEMA_CATALOG_PATH))
    # insights_catalog는 6단계 리포트 5장의 인사이트 인용에만 쓰는 보조 자료라,
    # 없어도(export_insights를 아직 안 돌렸어도) 앱 전체를 막지 않는다 —
    # 그래서 아래 필수 카탈로그 경고에는 넣지 않는다.
    insights_catalog = load_catalog(str(config.INSIGHTS_CATALOG_PATH))

    if metrics_catalog is None or schema_catalog is None:
        st.warning("카탈로그가 없습니다. export를 먼저 실행하세요.")
        st.code("python catalog/export_catalog.py", language="bash")
    else:
        n_metrics = metrics_catalog["_meta"]["항목_개수"]
        n_tables = schema_catalog["_meta"]["항목_개수"]
        generated_at = metrics_catalog["_meta"]["생성일시"]
        st.metric("지표 개수", n_metrics)
        st.metric("테이블 개수", n_tables)
        st.caption(f"카탈로그 생성일시: {generated_at}")

    st.divider()
    st.subheader("8단계 흐름")

    file_uploaded = st.session_state.df is not None
    step2_confirmed = st.session_state.step2_confirmed
    # 3단계는 게이트 승인뿐 아니라 계산까지 실제로 끝나야 "준비됨"이다 — 계산이 인증 실패
    # 등으로 통째로 실패했으면 검증할 계산 결과 자체가 없다.
    calc_ready = step2_confirmed and st.session_state.calc_result is not None
    validation_done = st.session_state.validation_result is not None
    validation_blocked = False
    if validation_done:
        _info = st.session_state.step2_confirmed_info or {}
        _computable_ids = {m["metric_id"] for m in _info.get("계산_대상_지표", [])}
        validation_blocked = _scope_validation(st.session_state.validation_result, _computable_ids)["전체판정"] == "차단"
    # 5단계는 4단계가 "준비됨"(차단 없음)일 때만 접근할 수 있다 — 차단된 결과를
    # 확인 게이트로 넘기지 않는다(CLAUDE.md 9절).
    step5_ready = validation_done and not validation_blocked
    step5_confirmed = st.session_state.step5_confirmed

    for step_no, label in STEPS:
        if step_no == 1:
            status = "완료" if file_uploaded else "진행중"
        elif step_no == 2:
            status = "완료" if step2_confirmed else ("진행중" if file_uploaded else "대기")
        elif step_no == 3:
            status = "완료" if validation_done else ("준비됨" if calc_ready else "대기")
        elif step_no == 4:
            status = "차단" if validation_blocked else ("완료" if step5_confirmed else ("준비됨" if validation_done else "대기"))
        elif step_no == 5:
            status = "완료" if step5_confirmed else ("차단" if validation_blocked else ("준비됨" if step5_ready else "대기"))
        elif step_no == 6:
            status = "완료" if st.session_state.report_md is not None else ("준비됨" if step5_confirmed else "대기")
        elif step_no == 7:
            status = "완료" if st.session_state.email_draft is not None else ("준비됨" if st.session_state.report_md is not None else "대기")
        elif step_no == 8:
            status = "완료" if st.session_state.approved else ("준비됨" if st.session_state.email_draft is not None else "대기")
        else:
            status = "대기"

        badge = common.status_badge(status, status)
        st.markdown(f"{step_no}. {label} &nbsp; {badge}", unsafe_allow_html=True)

    render_load_run_sidebar()


if st.session_state.df is not None:
    df = st.session_state.df
    size_kb = uploaded_file.size / 1024 if uploaded_file is not None else 0

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("파일명", st.session_state.filename)
    col2.metric("크기", f"{size_kb:.1f} KB")
    col3.metric("행 수", len(df))
    col4.metric("컬럼 수", len(df.columns))

    st.caption("컬럼 목록: " + ", ".join(df.columns.astype(str)))

    st.subheader("미리보기 (앞 5행)")
    st.dataframe(df.head())


for step_no, label in STEPS[1:]:
    st.header(f"{step_no}단계 — {label}")
    if step_no == 2 and st.session_state.df is not None:
        step2_result = render_step2(st.session_state.df, schema_catalog, metrics_catalog)
        render_step2_gate(uploaded_file, step2_result, metrics_catalog)
    elif step_no == 3:
        render_step3()
    elif step_no == 4:
        step4_status = "차단" if validation_blocked else ("완료" if step5_confirmed else ("준비됨" if validation_done else "대기"))
        if step4_status in ("준비됨", "완료"):
            render_step4(metrics_catalog)
        else:
            st.markdown(common.status_badge(step4_status, step4_status), unsafe_allow_html=True)
            if step4_status == "차단":
                st.error("3단계에서 차단된 항목이 있어 대시보드를 볼 수 없습니다. 3단계 결과를 확인하세요.")
    elif step_no == 5:
        step5_status = "완료" if step5_confirmed else ("차단" if validation_blocked else ("준비됨" if step5_ready else "대기"))
        if step5_status in ("준비됨", "완료"):
            render_step5(metrics_catalog)
        else:
            st.markdown(common.status_badge(step5_status, step5_status), unsafe_allow_html=True)
            if step5_status == "차단":
                st.error("3단계에서 차단된 항목이 있어 확인 게이트로 진행할 수 없습니다. 3단계 결과를 확인하세요.")
            else:
                st.caption("4단계 대시보드가 준비돼야 진행할 수 있습니다.")
    elif step_no == 6:
        if step5_confirmed:
            render_step6(metrics_catalog, schema_catalog, insights_catalog)
        else:
            st.markdown(common.status_badge("대기", "대기"), unsafe_allow_html=True)
            st.caption("5단계 확인이 끝나야 진행할 수 있습니다.")
    elif step_no == 7:
        if step5_confirmed and st.session_state.report_md is not None:
            render_step7(metrics_catalog, schema_catalog, insights_catalog)
        else:
            st.markdown(common.status_badge("대기", "대기"), unsafe_allow_html=True)
            st.caption("6단계 리포트가 준비돼야 진행할 수 있습니다.")
    elif step_no == 8:
        if step5_confirmed and st.session_state.email_draft is not None:
            render_step8()
        else:
            st.markdown(common.status_badge("대기", "대기"), unsafe_allow_html=True)
            st.caption("7단계 이메일 초안이 준비돼야 진행할 수 있습니다.")
    else:
        st.markdown(common.status_badge("대기", "대기"), unsafe_allow_html=True)
