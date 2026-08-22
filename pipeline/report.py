"""6단계 — 계산·검증 결과를 8장 구조 마크다운 리포트로 만든다.

CLAUDE.md 6절 "리포트 한계 절"과 7절 "화면과 문서의 시각 언어 일치" 원칙에 따라,
이 모듈은 화면(app.py)이 이미 계산·판정한 결과만 문장으로 옮긴다 — 여기서 새로
판정하거나 재계산하지 않는다.

8장 중 이 모듈이 문장을 직접 짓는 장(자동 생성)과, pipeline/manual_sections.py를
거쳐 사람이 쓴 글을 병합해 채우는 장이 나뉜다:

    1. Executive Summary   (자동)
    2. 배경·목적            (사람 — manual/sections.md에서 병합. 없으면 자리표시자)
    3. 데이터·방법론         (자동)
    4. 현황                (자동)
    5. 원인 분석            (사람 — 결론은 병합, 위키 관련 인사이트 인용은 자동으로 항상 붙음)
    6. 개선 제안            (사람 — manual/sections.md에서 병합. 없으면 자리표시자)
    7. 한계                (자동 — CLAUDE.md 6절의 고정 문장 + 이번 실행의 실제 한계 나열)
    8. 부록                (자동 — 검증 5종 전체 결과표, 통과 포함)

**금지 표현**: 자동 생성 장(1·3·4·7·8)의 문장에는 인과 단정("~때문에"),
제안("~해야 한다"), 가치판단("개선/악화/우려/위험")을 쓰지 않는다. 사실과
변동만 서술한다 — 판단이 필요한 문장은 2·5·6장(사람이 쓰는 장)의 몫이다.
실제 문장 조립은 pipeline/phrasing.py에 맡긴다 — 표현이 안전한지를 report.py가
매번 새로 판단하지 않고, phrasing.py가 이미 안전하게 만들어 놓은 문장만 쓴다.

phrasing.check_forbidden()에 의한 자체 검사는 **병합 전** 자동 생성 본문에만
돈다 — 5·6장은 원인·제안을 다루는 장이라 "때문에"·"해야 한다" 같은 표현이
정상이므로, 병합 후 전체 문서를 검사하면 사람이 쓴 정상적인 문장까지 매번
걸린다. 걸린 표현은 지금은 학습 단계라 리포트 맨 아래 "개발용" 절에 그대로
보여준다 — 실제 운영에서는 로그로만 남기고 리포트 본문에는 넣지 않아야 한다.

이 모듈 자체는 현재 시각을 스스로 읽지 않는다(CLAUDE.md 5-5절: 계산에 현재
시각을 쓰지 않는다 — 재현성이 깨진다). "생성일시"가 필요하면 호출자가
run_context에 넣어서 넘긴다. 다만 build_report()가 부르는
manual_sections.load_manual()은 manual/sections.md라는 파일 시스템 상태를
읽으므로, 그 파일 내용이 바뀌면 같은 run_context를 넣어도 결과가 달라진다 —
이건 의도된 것이다(사람이 5·6장을 고쳐 쓰면 리포트도 바뀌어야 한다). "같은
run_context + 같은 manual/sections.md"라면 build_report()는 항상 같은 결과를
돌려준다.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd
from fpdf import FPDF

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from pipeline import manual_sections, phrasing, validate  # noqa: E402


# ── 공통 유틸 ────────────────────────────────────────────────────

def _format_period(period) -> str:
    """run_context의 "기간"은 문자열·(시작,종료) 튜플·{"시작","종료"} dict 중
    무엇으로 와도 받는다 — app.py의 여러 지점(run_log·step2_confirmed_info)이
    서로 다른 모양으로 기간을 들고 있어서, 호출자가 어느 쪽을 넘기든 이 함수
    안에서 흡수한다.
    """
    if period is None:
        return "확인 불가"
    if isinstance(period, dict):
        start, end = period.get("시작"), period.get("종료")
    elif isinstance(period, (tuple, list)) and len(period) == 2:
        start, end = period
    else:
        return str(period)
    if not start or not end:
        return "확인 불가"
    return start if start == end else f"{start} ~ {end}"


def _summarize_calc_spec(entry: dict) -> str:
    """지표 정의(계산 명세)를 한 줄로 압축한다. 계산 구조 4종(기초형·비율형·
    파생형·변화율형)이 프론트매터에서 서로 다른 키를 쓰므로(원천/집계 vs
    분자/분모 vs 기준지표/시차), 어떤 키가 있는지로 구조를 판별한다 — 5주차
    나의_분석_워크플로우.md의 "여러 테이블·여러 지표에 걸칠 때의 규칙"이
    설명하는 바로 그 네 구조다.
    """
    계산 = entry.get("계산") or {}
    기간 = entry.get("기간") or {}

    단위 = 기간.get("단위")
    자리표시자 = 기간.get("자리표시자")
    period_bits = [b for b in (단위, 자리표시자) if b and b != "없음"]
    period_text = " ".join(period_bits) if period_bits else "확인 불가"

    def _side_text(side: dict) -> str:
        # "조건"이 분자·분모를 구분하는 유일한 단서인 경우가 많다(예:
        # low_usage_customer_rate는 분자·분모의 원천·집계가 완전히 같고
        # data_gb < 10 조건 하나로만 갈린다) — 빼면 둘이 같아 보이는 착시가 생긴다.
        bits = [f"원천 {side.get('원천', '확인 불가')}", f"집계 {side.get('집계', '확인 불가')}"]
        조건 = side.get("조건")
        if 조건:
            bits.append(f"조건 {조건}")
        return "·".join(bits)

    if "기준지표" in 계산:
        calc_text = f"기준지표 {계산.get('기준지표', '확인 불가')}, 시차 {계산.get('시차', '확인 불가')}"
    elif "분자" in 계산 and "분모" in 계산:
        분자, 분모 = 계산["분자"], 계산["분모"]
        if isinstance(분자, dict) and isinstance(분모, dict):
            calc_text = f"분자({_side_text(분자)}) / 분모({_side_text(분모)})"
        else:
            calc_text = f"분자 {분자} / 분모 {분모}"
    elif "원천" in 계산:
        calc_text = _side_text(계산)
    else:
        calc_text = "계산 명세 확인 불가"

    return f"{calc_text} · 기간: {period_text}"


def _header(run_context: dict) -> str:
    run_log = run_context.get("run_log") or {}
    metrics_catalog = run_context.get("metrics_catalog") or {}
    meta = metrics_catalog.get("_meta", {})

    기간_label = _format_period(run_context.get("기간"))
    생성일시 = run_context.get("생성일시") or run_log.get("확인_완료_시각") or run_log.get("확정_시각") or "확인 불가"

    lines = [
        f"# 월간 지표 리포트 — {기간_label}",
        "",
        f"- 생성일시: {생성일시}",
        f"- 대상 기간: {기간_label}",
        "- 생성 도구: auto-report",
        f"- 카탈로그 버전: {meta.get('생성일시', '확인 불가')} (지표 {meta.get('항목_개수', '확인 불가')}개)",
        "",
        "> 이 문서는 자동 생성되었습니다. 2·5·6장은 사람이 작성하며,",
        "> manual/sections.md에 쓴 내용이 있으면 아래에 병합되어 있습니다.",
    ]
    return "\n".join(lines)


def _person_written_placeholder(title: str, hint: str) -> str:
    return f"{title}\n\n> 이 장은 사람이 작성합니다.\n> 힌트: {hint}\n"


# ── 전월 대비 변동 순위 (1·4장이 공유) ────────────────────────────────

def _top_changed_rows(comparison_df, metrics_catalog: dict, n: int = 5) -> list[tuple[dict, float]]:
    """상대변화율 절대값이 큰 순으로 최대 n개 행을 (row, 적용임계값) 쌍으로 뽑는다.

    1장(Executive Summary)의 "무엇이 변했는가"와 4장의 요약 문장이 똑같은
    "변동이 큰 지표부터" 규칙을 쓰므로 여기 하나로 모았다 — 두 곳에 각자
    구현하면 정렬 기준이 조용히 갈라질 수 있다.

    임계값은 pipeline/validate.py가 3단계 검증에서 실제로 쓰는 것과 동일한
    함수(_mom_threshold)로 구한다 — 지표별 "변동임계값" 우선, 없으면
    config.MOM_THRESHOLD. 리포트가 검증과 다른 기준으로 "크다/작다"를
    말하면 화면(3단계)과 문서가 어긋난다(CLAUDE.md 7절).
    """
    if comparison_df is None or comparison_df.empty:
        return []
    valid = comparison_df[comparison_df["상대변화율"].notna()]
    if valid.empty:
        return []
    ranked = valid.reindex(valid["상대변화율"].abs().sort_values(ascending=False).index)

    result: list[tuple[dict, float]] = []
    for _, r in ranked.head(n).iterrows():
        threshold, _ = validate._mom_threshold(metrics_catalog, r["metric_id"], config.MOM_THRESHOLD)
        result.append((r.to_dict(), threshold))
    return result


# ── 1. Executive Summary (자동 + 사람 절 1개) ──────────────────────

def section_1_summary(run_context: dict) -> str:
    """자동으로 답할 수 있는 세 가지("무엇을 계산했는가"·"무엇이 변했는가"·
    "검증 상태")만 채운다. "그래서 무엇이 중요한가"는 관찰 여러 개 중 어느
    것이 실제로 의미 있는지 고르는 판단이라 사람 몫으로 남긴다 — 3장·4장과
    같은 자동/사람 경계선이다.
    """
    metrics_catalog = run_context.get("metrics_catalog") or {}
    run_log = run_context.get("run_log") or {}
    comparison_df = run_context.get("comparison")
    validation = run_context.get("validation") or {}
    metrics_df = run_context.get("metrics")

    target_metrics = run_log.get("계산_대상_지표") or []
    if target_metrics:
        n_metrics = len(target_metrics)
    elif metrics_df is not None and not metrics_df.empty:
        n_metrics = metrics_df["metric_id"].nunique()
    else:
        n_metrics = 0

    lines = ["## 1. Executive Summary", "", "### 무엇을 계산했는가", ""]
    lines.append(f"- 대상 기간: {_format_period(run_context.get('기간'))}")
    lines.append(f"- 계산 지표: {n_metrics}개")
    lines.append("")

    lines.append("### 무엇이 변했는가")
    lines.append("")
    top_rows = _top_changed_rows(comparison_df, metrics_catalog)
    if top_rows:
        for row, threshold in top_rows:
            lines.append(f"- {phrasing.describe_change(row, threshold)}")
    else:
        lines.append("- 전월 대비 비교 가능한 지표 없음")
    lines.append("")

    lines.append("### 검증 상태")
    lines.append("")
    lines.append(f"- 전체 판정: {validation.get('전체판정', '확인 불가')}")
    lines.append(f"- 차단 {validation.get('차단수', 0)}건, 경고 {validation.get('경고수', 0)}건")
    lines.append("")

    lines.append("### 핵심 시사점")
    lines.append("")
    lines.append("> 이 절은 사람이 작성합니다.")
    lines.append("> 힌트: 위 변동 중 어느 것이 실제로 중요한지, 5장(원인 분석)에서 다룰 우선순위를 밝히세요.")
    lines.append("")

    return "\n".join(lines)


# ── 2. 배경·목적 (사람) ────────────────────────────────────────────

def section_2_background(run_context: dict) -> str:
    return _person_written_placeholder(
        "## 2. 배경·목적",
        "이번 리포트를 왜 지금 만드는지, 어떤 의사결정에 쓰이는지 서술하세요.",
    )


# ── 3. 데이터·방법론 (자동) ─────────────────────────────────────────

def section_3_data_methodology(run_context: dict) -> str:
    metrics_catalog = run_context.get("metrics_catalog") or {}
    meta = metrics_catalog.get("_meta", {})
    run_log = run_context.get("run_log") or {}
    metrics_df = run_context.get("metrics")

    lines = ["## 3. 데이터·방법론", "", "### 대상 데이터", ""]
    lines.append(f"- 파일명: {run_context.get('파일명', '확인 불가')}")
    lines.append(f"- 판정 테이블: {run_context.get('판정_테이블', '확인 불가')}")
    lines.append(f"- 대상 기간: {_format_period(run_context.get('기간'))}")
    lines.append(f"- 행수: {run_context.get('행수', '확인 불가')}")
    lines.append("")

    lines.append("### 카탈로그")
    lines.append("")
    lines.append(f"- 카탈로그 생성일시: {meta.get('생성일시', '확인 불가')}")
    lines.append(f"- 지표 총 개수: {meta.get('항목_개수', '확인 불가')}")
    lines.append("")

    # 계산_대상_지표가 run_log에 있으면 그 범위로 좁힌다 — metrics_df에는
    # 파생 지표가 재귀로 필요로 하는 의존 지표(예: arpu가 참조하는
    # active_customers_contract)까지 섞여 있을 수 있어서, 이번 실행이
    # "계산 대상"으로 판정한 지표만 골라 보여준다(app.py의 computable_ids와
    # 같은 원리).
    target_metrics = run_log.get("계산_대상_지표") or []
    target_ids = {m["metric_id"] for m in target_metrics} if target_metrics else None

    lines.append("### 계산한 지표")
    lines.append("")
    if metrics_df is not None and not metrics_df.empty:
        rows = metrics_df if target_ids is None else metrics_df[metrics_df["metric_id"].isin(target_ids)]
        rows = rows.sort_values("metric_id")
        if rows.empty:
            lines.append("- 계산된 지표 없음")
        for _, r in rows.iterrows():
            entry = metrics_catalog.get(r["metric_id"], {})
            spec = _summarize_calc_spec(entry)
            lines.append(f"- **{r['지표명']}** (`{r['metric_id']}`, {r['유형']}) — {spec}")
    else:
        lines.append("- 계산된 지표 없음")
    lines.append("")

    lines.append("### 부분 갱신")
    lines.append("")
    if metrics_df is not None and not metrics_df.empty and "부분갱신" in metrics_df.columns:
        partial_rows = metrics_df[metrics_df["부분갱신"].astype(bool)]
        if target_ids is not None:
            partial_rows = partial_rows[partial_rows["metric_id"].isin(target_ids)]

        table_name = run_context.get("판정_테이블")
        other_sources: set[str] = set()
        for _, r in partial_rows.iterrows():
            sources = [s.strip() for s in str(r.get("원천", "")).split(",") if s.strip()]
            other_sources.update(s for s in sources if s != table_name)

        if other_sources:
            lines.append(f"- 이번 업로드({table_name})에 포함되지 않아 갱신되지 않은 테이블: {', '.join(sorted(other_sources))}")
            영향_지표 = sorted(set(partial_rows["지표명"]))
            lines.append(f"- 영향받는 지표: {', '.join(영향_지표)}")
        else:
            lines.append("- 부분 갱신 지표 없음")
    else:
        lines.append("- 부분 갱신 지표 없음")
    lines.append("")

    return "\n".join(lines)


# ── 4. 현황 (자동) ────────────────────────────────────────────────

def section_4_status(run_context: dict) -> str:
    metrics_catalog = run_context.get("metrics_catalog") or {}
    comparison_df = run_context.get("comparison")
    validation = run_context.get("validation") or {}

    lines = ["## 4. 현황", "", "### 요약", ""]
    # 변동이 큰 지표를 먼저 문장으로 짚고, 아래 표로 전체를 보여준다 —
    # 표만 있으면 17개 지표를 전부 훑어야 어디가 크게 움직였는지 알 수
    # 있어서, 순위가 이미 매겨진 문장을 앞에 둔다(1장과 같은 정렬 규칙).
    top_rows = _top_changed_rows(comparison_df, metrics_catalog)
    if top_rows:
        for row, threshold in top_rows:
            lines.append(f"- {phrasing.describe_change(row, threshold)}")
    else:
        lines.append("- 전월 대비 비교 가능한 지표 없음")
    lines.append("")

    lines.append("### 지표별 당월 값")
    lines.append("")

    if comparison_df is not None and not comparison_df.empty:
        lines.append("| 지표명 | 당월 | 전월 | 변화 |")
        lines.append("|---|---|---|---|")
        for _, r in comparison_df.sort_values("metric_id").iterrows():
            유형, 지표명 = r["유형"], r["지표명"]
            당월_text = phrasing.fmt_value(r["당월"], 유형, 지표명)
            전월_text = "—" if pd.isna(r.get("전월")) else phrasing.fmt_value(r["전월"], 유형, 지표명)
            변화_text = phrasing.fmt_change(r)
            lines.append(f"| {지표명} | {당월_text} | {전월_text} | {변화_text} |")
    else:
        lines.append("전월 대비 자료 없음.")
    lines.append("")

    lines.append("### 전월 대비 변동이 큰 지표")
    lines.append("")
    mom_warnings = _mom_warning_rows(validation)
    if mom_warnings:
        for row in mom_warnings:
            entry = metrics_catalog.get(row["대상지표"], {})
            지표명 = entry.get("지표명", row["대상지표"])
            lines.append(f"- `{지표명}` — {row['상세']}")
    else:
        lines.append("해당 지표 없음.")
    lines.append("")

    return "\n".join(lines)


# ── 5. 원인 분석 (사람 + 인사이트 인용) ─────────────────────────────

def _mom_warning_rows(validation: dict) -> list[dict]:
    """검증에서 "전월 대비 이상 변동"으로 경고가 난 검증 결과 행만 뽑는다.

    4장의 "전월 대비 변동이 큰 지표"와 5장의 인사이트 인용 대상이 똑같이
    "임계값을 초과한 지표"를 가리켜야 한다 — 4장은 이 임계값 초과를 이미
    검증(3단계)에서 판정한 결과 그대로 보여주고, 5장은 그 지표들에 대해서만
    인사이트를 찾는다. 필터를 두 곳에 따로 적어두면 조용히 갈라질 수 있어서
    하나로 모았다.
    """
    return [
        row
        for row in validation.get("항목별_결과", [])
        if row.get("검증명") == "전월 대비 이상 변동" and row.get("판정") == "경고"
    ]


_LABEL_ONLY_RE = re.compile(r"^\*\*[^*]+\*\*\s*(\([^)]*\))?[.:]?$")


def _first_lines(text: str | None, n: int = 3) -> list[str]:
    """긴 텍스트(시사점 절 등)에서 앞쪽 n줄만 뽑아 인용용으로 짧게 만든다.

    원문이 "- " 불릿으로 시작하는 줄이 많아서, 그 표시를 떼고 다시 통일된
    형태로 붙여야 인용 목록 안에서 이중 불릿("- - ...")이 안 생긴다.

    "**쓸 수 있는 문장**"처럼 줄 전체가 굵은 라벨뿐인 소제목 줄은 건너뛴다 —
    i-009처럼 시사점 절 안을 "쓸 수 있는 문장/쓸 수 없는 문장"으로 다시 나눈
    노트가 있는데, 그런 라벨 줄만 3줄 인용하면 실제 문장이 하나도 안 남는다.
    라벨 줄 자체를 지우는(요약을 새로 쓰는) 게 아니라 건너뛰고 다음 실제
    문장으로 넘어갈 뿐이라, 원문을 바꿔 쓰는 것과는 다르다.
    """
    if not text:
        return []
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip()]

    result: list[str] = []
    for ln in raw_lines:
        cleaned = ln.lstrip("-•").strip()
        if _LABEL_ONLY_RE.match(cleaned):
            continue
        result.append(cleaned)
        if len(result) >= n:
            break
    return result


def _find_related_insights(metric_id: str, metrics_catalog: dict, insights_catalog: dict) -> tuple[list[str], str]:
    """지표 하나에 관련된 인사이트 id 목록을 찾는다. 반환하는 두 번째 값은
    찾은 방법("본문링크"/"태그 교집합"/"없음")이다.

    1순위가 정의서 본문 링크인 이유: 그건 지표를 정의한 사람이 실제로 이
    인사이트를 참고했다고 직접 남긴 연결이라 가장 신뢰도가 높다. 그 링크가
    하나도 없을 때만 2순위(태그 교집합)로 내려간다 — 태그가 겹친다고 실제로
    관련 있다는 보장은 없어서(우연히 같은 주제 태그를 썼을 수도 있다), 더
    확실한 신호가 있으면 그쪽을 항상 우선한다. 어느 방법으로 찾았는지를
    5장 인용에 그대로 남기는 이유도 같다 — 사람이 신뢰도를 가늠할 수 있어야
    한다.
    """
    entry = metrics_catalog.get(metric_id, {})

    본문링크 = [i for i in (entry.get("관련인사이트_본문링크") or []) if i in insights_catalog]
    if 본문링크:
        return 본문링크, "본문링크"

    metric_tags = set(entry.get("tags") or [])
    if metric_tags:
        candidates = [
            insight_id
            for insight_id, insight_entry in insights_catalog.items()
            if insight_id != "_meta" and metric_tags & set(insight_entry.get("tags") or [])
        ]
        if candidates:
            return sorted(candidates), "태그 교집합"

    return [], "없음"


_FIND_METHOD_LABEL = {"본문링크": "정의서 본문 링크", "태그 교집합": "지표·인사이트 태그 교집합"}


def section_5_causes(run_context: dict) -> str:
    """5장 본문은 여전히 사람이 쓴다 — 원인 판단이라 CLAUDE.md 1절이 자동
    작성을 금지한 영역이다. 이 함수가 하는 일은 그 판단에 쓸 재료(위키에
    이미 있는 관련 분석)를 인용해 모아 두는 것뿐이다: 무엇을 찾았는지만
    보여주고, 그걸로 무엇을 판단할지는 쓰지 않는다.
    """
    metrics_catalog = run_context.get("metrics_catalog") or {}
    insights_catalog = run_context.get("insights_catalog") or {}
    validation = run_context.get("validation") or {}

    lines = [
        "## 5. 원인 분석",
        "",
        "> 이 장은 사람이 작성합니다.",
        "> 아래 관련 분석을 근거로 원인을 판정하세요.",
        "",
        "### 참고 — 위키에서 찾은 관련 분석",
        "",
    ]

    metric_ids = [row["대상지표"] for row in _mom_warning_rows(validation)]
    if not metric_ids:
        lines.append("전월 대비 임계값을 초과한 지표 없음.")
        lines.append("")
        return "\n".join(lines)

    for metric_id in metric_ids:
        entry = metrics_catalog.get(metric_id, {})
        지표명 = entry.get("지표명", metric_id)
        lines.append(f"#### {지표명}")
        lines.append("")

        insight_ids, method = _find_related_insights(metric_id, metrics_catalog, insights_catalog)
        if not insight_ids:
            lines.append("관련 분석 없음.")
            lines.append("")
            continue

        method_label = _FIND_METHOD_LABEL.get(method, method)
        for insight_id in insight_ids:
            insight = insights_catalog.get(insight_id, {})
            제목 = insight.get("제목", insight_id)
            confidence = insight.get("confidence", "확인 불가")
            요약_lines = _first_lines(insight.get("시사점"))

            lines.append(f"- **{제목}** (`{insight_id}`, confidence: {confidence}) — 찾은 방법: {method_label}")
            if 요약_lines:
                for ln in 요약_lines:
                    lines.append(f"  - {ln}")
            else:
                lines.append("  - (시사점 내용 없음)")
        lines.append("")

    return "\n".join(lines)


# ── 6. 개선 제안 (사람) ────────────────────────────────────────────

def section_6_recommendations(run_context: dict) -> str:
    return _person_written_placeholder(
        "## 6. 개선 제안",
        "관찰된 변동에 대한 대응 방안과 우선순위를 근거와 함께 서술하세요.",
    )


# ── 7. 한계 ──────────────────────────────────────────────────────

def section_7_limitations(run_context: dict) -> str:
    """CLAUDE.md 6절: "이 검증은 기계적 점검만 수행했으며, 혼입 변수·역인과
    검토는 포함되지 않았다"는 문장은 결과와 무관하게 항상 들어간다 — 검증
    통과가 실제보다 강한 신뢰를 주면 안 되기 때문이다. 나머지 소절은 이번
    실행에서 실제로 있었던 한계(표본부족·유효구간 확장·부분갱신)만 사실로
    나열한다 — 3·4장에도 각각 나오는 정보지만, 여기서는 "리포트가 어디까지
    믿을 수 있는가"를 한곳에 모아 보여주는 게 목적이라 중복이 아니다.
    """
    validation = run_context.get("validation") or {}
    metrics_df = run_context.get("metrics")
    run_log = run_context.get("run_log") or {}

    lines = ["## 7. 한계", ""]

    lines.append("> 이 검증은 기계적 점검만 수행했으며, 혼입 변수·역인과 검토는 포함되지 않았습니다.")
    lines.append("")

    lines.append("### 자동 검증하지 않은 것")
    lines.append("")
    not_validated = validation.get("자동검증하지_않은_것") or []
    if not_validated:
        for item in not_validated:
            lines.append(f"- {item}")
    else:
        lines.append("- 확인 불가")
    lines.append("")

    lines.append("### 표본 부족 지표")
    lines.append("")
    if metrics_df is not None and not metrics_df.empty and "status" in metrics_df.columns:
        under = metrics_df[metrics_df["status"] == "표본부족"]
        if not under.empty:
            for _, r in under.sort_values("metric_id").iterrows():
                n = r.get("sample_size")
                n_text = f"{n:,.0f}" if pd.notna(n) else "확인 불가"
                lines.append(f"- {r['지표명']} — 표본 {n_text}건, 결론 근거로 쓰지 않음")
        else:
            lines.append("- 없음")
    else:
        lines.append("- 확인 불가")
    lines.append("")

    lines.append("### 유효구간 확장")
    lines.append("")
    확장 = run_log.get("유효구간_확장") or {}
    if 확장.get("필요여부"):
        승인_text = "이번 실행에서 확장 승인됨" if 확장.get("승인여부") else "확장 승인 기록 없음"
        lines.append(f"- 위키 정의서 유효구간을 벗어난 지표가 있었습니다 — {승인_text}.")
        lines.append("- 정의서가 갱신되기 전까지, 이 승인은 이번 실행에만 적용됩니다.")
    else:
        lines.append("- 없음")
    lines.append("")

    lines.append("### 부분 갱신 지표")
    lines.append("")
    partial = run_log.get("부분_갱신_지표") or []
    if partial:
        for r in partial:
            지표명 = r.get("지표명", r.get("metric_id"))
            lines.append(f"- {지표명} — 원천 테이블 중 일부만 이번 업로드로 갱신됐습니다.")
    else:
        lines.append("- 없음")
    lines.append("")

    return "\n".join(lines)


# ── 8. 부록 ──────────────────────────────────────────────────────

def section_8_appendix(run_context: dict) -> str:
    """검증 5종의 전체 결과(통과 포함)를 표로 남긴다. 3·4장은 경고·차단만
    요약해서 보여주므로, 무엇을 검사해서 통과했는지까지 포함한 전체 기록은
    이 부록에만 있다 — "검증했다"는 사실 자체를 나중에 추적할 수 있어야
    한다(CLAUDE.md 5-5절 재현성과 같은 이유).
    """
    validation = run_context.get("validation") or {}
    items = validation.get("항목별_결과") or []

    lines = ["## 8. 부록", "", "### 검증 전체 결과", ""]
    if items:
        lines.append("| 검증명 | 대상지표 | 판정 | 상세 |")
        lines.append("|---|---|---|---|")
        for r in items:
            대상 = r.get("대상지표") or "-"
            상세 = str(r.get("상세", "")).replace("|", "\\|")
            lines.append(f"| {r.get('검증명', '-')} | {대상} | {r.get('판정', '-')} | {상세} |")
    else:
        lines.append("검증 결과 없음.")
    lines.append("")

    return "\n".join(lines)


# ── 자체 검사 ────────────────────────────────────────────────────

def _build_forbidden_dev_note(issues: list[str]) -> str:
    """phrasing.check_forbidden()이 찾은 표현을 리포트 맨 아래에 보이는
    "개발용" 절로 붙인다. 지금은 학습 단계라 화면에 그대로 노출한다 —
    실제 운영으로 넘어가면 이 절은 로그로만 남기고 build_report()의
    반환값에는 넣지 않아야 한다(이 함수를 호출하는 곳을 바꾸면 된다).
    """
    lines = [
        "---",
        "",
        "## 개발용 — 금지 표현 자체 검사",
        "",
        "> 학습용으로 화면에 표시합니다. 실제 운영에서는 로그로만 남기고 리포트 본문에는 넣지 않습니다.",
        "",
    ]
    lines.extend(f"- {issue}" for issue in issues)
    return "\n".join(lines)


# ── 조립 ─────────────────────────────────────────────────────────

def _canonical_period(run_context: dict) -> str:
    """manual/sections.md의 "대상기간"과 비교할 단일 "YYYY-MM" 문자열을 만든다.

    run_context["기간"]은 app.py가 항상 "2025-01 ~ 2025-01"처럼 범위
    형식으로 넘긴다(같은 달이어도 시작·종료를 둘 다 적는 관례라서다).
    반면 사람이 manual/sections.md에 쓰는 "대상기간"은 자연스럽게 "2025-01"
    하나뿐이다. 이 둘을 그대로 문자열 비교하면 같은 기간인데도 매번
    "이전 기간입니다" 경고가 뜬다. 그래서 실제 계산된 달(metrics의 month
    컬럼)이 있으면 그걸 최우선으로 쓰고, 없으면 "기간" 문자열에서 " ~ "
    앞부분만 취한다.
    """
    metrics_df = run_context.get("metrics")
    if metrics_df is not None and not metrics_df.empty and "month" in metrics_df.columns:
        return str(metrics_df["month"].max())

    기간 = run_context.get("기간")
    if isinstance(기간, str) and " ~ " in 기간:
        return 기간.split(" ~ ", 1)[0].strip()
    return _format_period(기간)


def build_report(run_context: dict) -> dict:
    """run_context 하나로 8장 구조 마크다운 문서를 만들고, 2·5·6장을
    manual/sections.md의 사람 작성 글로 병합한다.

    run_context 필수 키:
        파일명, 판정_테이블, 기간, 행수 — 1·2단계에서 확정된 값
        metrics       — pipeline/calculate.calculate()가 돌려주는 DataFrame
        comparison    — pipeline/compare.compare()가 돌려주는 DataFrame
        validation    — pipeline/validate.validate_all()이 돌려주는 dict
        metrics_catalog, schema_catalog — catalog/*.json을 읽은 dict
        insights_catalog(선택) — catalog/insights_catalog.json을 읽은 dict.
            5장의 인사이트 인용에만 쓰인다 — 없으면(export_insights를 아직
            안 돌렸으면) 5장이 전부 "관련 분석 없음"으로 나올 뿐, 나머지
            장은 그대로 만들어진다.
        run_log       — run_log.json에 쓰는 것과 같은 dict
        생성일시(선택) — 없으면 run_log의 확인/확정 시각으로 대신한다

    반환값은 문자열이 아니라 dict다 — "병합된 장 목록·미작성 장 목록·경고를
    함께 반환"하려면 최종 마크다운 하나만으로는 호출자(6단계 화면)가 그
    정보를 알 방법이 없다:
        {
            "markdown": 최종 마크다운(2·5·6장이 병합된 것),
            "치환된_장": [2, 5, ...],
            "남은_장": [6, ...],       # 아직 사람이 안 쓴 장
            "경고": ["이전 기간(...) 내용입니다", ...],
        }

    금지 표현 자체 검사(phrasing.check_forbidden)는 병합 *전* 자동 생성
    본문(1·3·4·7·8장)에만 돈다 — 5·6장은 원인·제안을 다루는 장이라 "때문에"·
    "해야 한다" 같은 표현이 오히려 정상이므로, 병합 후 문서를 통째로 검사하면
    사람이 쓴 정상적인 문장까지 매번 걸린다.
    """
    sections = [
        _header(run_context),
        section_1_summary(run_context),
        section_2_background(run_context),
        section_3_data_methodology(run_context),
        section_4_status(run_context),
        section_5_causes(run_context),
        section_6_recommendations(run_context),
        section_7_limitations(run_context),
        section_8_appendix(run_context),
    ]
    body = "\n\n".join(s.strip("\n") for s in sections) + "\n"

    issues = phrasing.check_forbidden(body)
    if issues:
        body = body.rstrip("\n") + "\n\n" + _build_forbidden_dev_note(issues) + "\n"

    period = _canonical_period(run_context)
    manual = manual_sections.load_manual(period)
    merged_md, replaced, remaining = manual_sections.merge_into_report(body, manual)

    return {
        "markdown": merged_md,
        "치환된_장": replaced,
        "남은_장": remaining,
        "경고": manual.get("_경고", []),
    }


# ── PDF 생성 ─────────────────────────────────────────────────────
#
# CLAUDE.md 7절 하드 제약: PDF는 fpdf2 + Noto Sans KR 서브셋으로 만든다
# (Malgun Gothic은 재배포 불가). kaleido(Plotly 정적 이미지)는 이 환경에서
# 불안정하므로 차트 이미지는 넣지 않는다 — 텍스트·표만으로 구성한다.
#
# 아래 렌더러는 report.md의 특정 장(예: "6장은 항상 이런 표 컬럼을 가진다")을
# 가정하지 않는다. "## N. 제목" 헤딩과 그 안의 "### 소제목"·표·인용·문단을
# 발견한 순서 그대로 그릴 뿐이다 — 7·8장처럼 지금은 제목만 있다가 나중에
# 내용이 채워지는 장이 있어서, 장별 전용 파서를 만들면 내용이 바뀔 때마다
# 이 함수를 다시 고쳐야 한다(CLAUDE.md 3절과 같은 원칙: 파서가 내용을 추측해
# 해석하지 않는다).

_PDF_INK = (15, 23, 42)
_PDF_MUTED = (100, 116, 139)
_PDF_ACCENT = (59, 130, 246)
_PDF_RULE = (226, 232, 240)

_PDF_SECTION_RE = re.compile(r"^## (.+)$", re.MULTILINE)
_PDF_TITLE_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)


class _ReportPDF(FPDF):
    def footer(self):
        self.set_y(-15)
        self.set_font("NotoKR", "", 8)
        self.set_text_color(*_PDF_MUTED)
        self.cell(0, 10, f"{self.page_no()}", align="C")


# 위키 인사이트 노트 등 사람이 쓴 원문에는 "−"(U+2212, 유니코드 마이너스 기호)처럼
# 이 폰트 서브셋에 없는 글자가 섞여 들어올 수 있다. 원문(위키·인사이트 카탈로그)은
# 고치지 않는다(CLAUDE.md 3절: 앱이 정의·원문을 조용히 바꾸지 않는다) — PDF 렌더링
# 직전에만 시각적으로 동치인 ASCII 문자로 바꿔 폰트 경고·빈 글리프를 막는다.
_PDF_CHAR_MAP = {
    "−": "-",  # − MINUS SIGN → -
    "–": "-",  # – EN DASH → -
    "—": "-",  # — EM DASH → -
    "≥": ">=",  # ≥ GREATER-THAN OR EQUAL TO
    "≤": "<=",  # ≤ LESS-THAN OR EQUAL TO
    "≈": "~=",  # ≈ ALMOST EQUAL TO
    "≠": "!=",  # ≠ NOT EQUAL TO
}


def _pdf_sanitize(text: str) -> str:
    for src, dst in _PDF_CHAR_MAP.items():
        text = text.replace(src, dst)
    return text


def _pdf_parse_table(md_text: str) -> list[list[str]]:
    lines = [ln for ln in md_text.strip().split("\n") if ln.strip().startswith("|")]
    if len(lines) < 2:
        return []
    header = [_pdf_sanitize(c.strip().strip("*")) for c in lines[0].strip("|").split("|")]
    rows = [header]
    for line in lines[2:]:
        cells = [_pdf_sanitize(c.strip().strip("*")) for c in line.strip("|").split("|")]
        if len(cells) == len(header):
            rows.append(cells)
    return rows


def _pdf_add_table(pdf: _ReportPDF, rows: list[list[str]]) -> None:
    if not rows:
        return
    pdf.set_font("NotoKR", "", 9)
    pdf.set_draw_color(*_PDF_INK)
    with pdf.table(rows, text_align="LEFT", line_height=5):
        pass
    pdf.set_draw_color(*_PDF_INK)
    pdf.ln(2)


def _pdf_render_section_body(pdf: _ReportPDF, text: str) -> None:
    """장 본문을 빈 줄 기준 블록으로 나눠, 블록 종류(소제목·표·인용·구분선·문단)를
    첫 글자만 보고 판별해 순서대로 그린다.
    """
    blocks = re.split(r"\n\s*\n", text.strip())
    for block in blocks:
        block = block.strip()
        if not block:
            continue

        if block == "---":
            pdf.ln(1)
            pdf.set_draw_color(*_PDF_RULE)
            pdf.set_line_width(0.3)
            pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
            pdf.set_draw_color(*_PDF_INK)
            pdf.set_line_width(0.2)
            pdf.ln(3)
        elif block.startswith("### "):
            pdf.set_font("NotoKR", "B", 11.5)
            pdf.set_text_color(*_PDF_INK)
            pdf.multi_cell(0, 7, _pdf_sanitize(block[4:].strip()), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)
        elif block.startswith("|"):
            _pdf_add_table(pdf, _pdf_parse_table(block))
        elif block.startswith(">"):
            quote = "\n".join(ln.lstrip("> ").strip() for ln in block.splitlines())
            pdf.set_font("NotoKR", "", 9.5)
            pdf.set_text_color(*_PDF_MUTED)
            pdf.multi_cell(0, 5.5, _pdf_sanitize(quote), new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)
        else:
            pdf.set_font("NotoKR", "", 10.5)
            pdf.set_text_color(*_PDF_INK)
            pdf.multi_cell(0, 6.5, _pdf_sanitize(block), markdown=True, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(2)


def build_pdf(markdown: str, creation_date=None) -> bytes:
    """리포트 마크다운(build_report()의 "markdown" 값)을 PDF 바이트로 만든다.

    폰트가 없으면(fonts/에 NotoSansKR-Regular.ttf·NotoSansKR-Bold.ttf가 없으면)
    FileNotFoundError를 낸다 — Malgun Gothic으로 조용히 대체하지 않는다
    (CLAUDE.md 7절 하드 제약).

    creation_date를 주면 PDF 내부 메타데이터(/CreationDate)를 그 값으로 고정한다
    — 안 주면 fpdf2가 자기 wall-clock으로 채운다. 화면에 보이는 "생성일시"는
    이미 run_context에서 고정할 수 있는데(run_pipeline.py --as-of), PDF 안쪽
    메타데이터만 매번 실행 시각으로 남으면 같은 입력으로 다시 만들어도 파일이
    바이트 단위로 달라진다 — scripts/build_snapshot.py가 이 값을 고정해서 쓴다
    (CLAUDE.md 5-5절 재현성).
    """
    font_regular = config.FONTS_DIR / "NotoSansKR-Regular.ttf"
    font_bold = config.FONTS_DIR / "NotoSansKR-Bold.ttf"
    if not font_regular.exists() or not font_bold.exists():
        raise FileNotFoundError(
            f"한글 폰트가 없습니다 — {config.FONTS_DIR}에 NotoSansKR-Regular.ttf·NotoSansKR-Bold.ttf를 넣으세요."
        )

    first_section = _PDF_SECTION_RE.search(markdown)
    cover = markdown[: first_section.start()] if first_section else markdown
    body = markdown[first_section.start():] if first_section else ""

    title_match = _PDF_TITLE_RE.search(cover)
    title = _pdf_sanitize(title_match.group(1).strip()) if title_match else "리포트"
    meta_lines = [_pdf_sanitize(ln.strip()[2:].strip()) for ln in cover.splitlines() if ln.strip().startswith("- ")]

    pdf = _ReportPDF(format="A4")
    if creation_date is not None:
        pdf.set_creation_date(creation_date)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_font("NotoKR", "", str(font_regular))
    pdf.add_font("NotoKR", "B", str(font_bold))
    pdf.set_margins(18, 16, 18)
    pdf.add_page()

    # ── 표지 ──
    pdf.set_font("NotoKR", "B", 20)
    pdf.set_text_color(*_PDF_INK)
    pdf.multi_cell(0, 11, title, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("NotoKR", "", 9.5)
    pdf.set_text_color(*_PDF_MUTED)
    for ln in meta_lines:
        pdf.multi_cell(0, 5.5, ln, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_draw_color(*_PDF_RULE)
    pdf.set_line_width(0.3)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.w - pdf.r_margin, pdf.get_y())
    pdf.set_draw_color(*_PDF_INK)
    pdf.set_line_width(0.2)

    # ── 본문 — "## N. 제목" 단위 ──
    matches = list(_PDF_SECTION_RE.finditer(body))
    for i, m in enumerate(matches):
        heading = _pdf_sanitize(m.group(1).strip())
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        section_body = body[start:end].strip()

        pdf.ln(6)
        pdf.set_font("NotoKR", "B", 14)
        pdf.set_text_color(*_PDF_INK)
        pdf.multi_cell(0, 8, heading, new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(*_PDF_ACCENT)
        pdf.set_line_width(0.6)
        y = pdf.get_y() + 1
        pdf.line(pdf.l_margin, y, pdf.l_margin + 26, y)
        pdf.set_draw_color(*_PDF_INK)
        pdf.set_line_width(0.2)
        pdf.ln(4)

        _pdf_render_section_body(pdf, section_body)

    return bytes(pdf.output())
