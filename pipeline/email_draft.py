"""7단계 — 발송 준비된 이메일 초안을 생성한다.

이메일 초안은 제목·수신자·본문(HTML+텍스트)·첨부 목록만 포함한다.
실제 발송은 하지 않는다(CLAUDE.md 5-3절).
수신자는 config의 예시값을 쓴다 (CLAUDE.md 5-3절).
첨부는 파일 목록만 — 실제 첨부는 8주차(CLAUDE.md 8절).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from pipeline import phrasing, report, validate  # noqa: E402


def _extract_month_from_period(period) -> str:
    """기간에서 월(YYYY-MM)을 추출한다.

    run_context의 "기간"은 report._format_period와 마찬가지로 문자열·
    (시작,종료) 튜플·{"시작","종료"} dict 중 무엇으로 와도 받는다 — app.py의
    여러 지점이 서로 다른 모양으로 기간을 들고 있어서다(report.py의
    _format_period와 같은 이유). report._format_period로 먼저 정규화한 뒤
    "~" 앞부분(시작월)만 취한다.
    """
    formatted = report._format_period(period)
    if " ~ " in formatted:
        return formatted.split(" ~ ")[0].strip()
    return formatted


def _build_subject(run_context: dict, validation: dict, report_result: dict) -> str:
    """제목 생성.

    형식: [월간 리포트] CS 지표 리포트 YYYY-MM
    경고 있으면: (확인 필요) 추가
    미작성 장 있으면: (초안) 추가
    """
    month = _extract_month_from_period(run_context.get("기간"))
    subject = f"{config.EMAIL_SUBJECT_PREFIX} CS 지표 리포트 {month}"

    # 검증 경고 확인
    if validation.get("경고수", 0) > 0:
        subject += " (확인 필요)"

    # 미작성 장 확인
    if report_result.get("남은_장"):
        subject += " (초안)"

    return subject


def _format_attachment_list(run_dir: Path) -> list[dict]:
    """첨부 목록 생성 (파일명, 경로, 크기만 — 실제 첨부는 아님)."""
    attachments = []
    for filename in ["report.md", "report.pdf", "metrics.csv", "comparison.csv"]:
        filepath = run_dir / filename
        if filepath.exists():
            size = filepath.stat().st_size
            attachments.append({
                "filename": filename,
                "path": str(filepath),
                "size": size,
            })
    return attachments


def _format_size(size_bytes: int) -> str:
    """파일 크기를 읽기 좋은 형식으로."""
    if size_bytes < 1024:
        return f"{size_bytes}B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f}KB"
    return f"{size_bytes / (1024 * 1024):.1f}MB"


def _is_missing(value) -> bool:
    """값이 누락되었는지 확인한다."""
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _core_metrics_table(comparison_df: pd.DataFrame, metrics_catalog: dict, n: int = 5) -> tuple[str, str]:
    """핵심 지표 표를 HTML과 텍스트로 생성한다.

    상대변화율이 큰 상위 n개 지표를 표로 보여준다.
    반환: (html_table, text_table)
    """
    if comparison_df is None or comparison_df.empty:
        empty_html = "<p>비교 가능한 지표 없음</p>"
        empty_text = "비교 가능한 지표 없음"
        return empty_html, empty_text

    top_rows = report._top_changed_rows(comparison_df, metrics_catalog, n=n)
    if not top_rows:
        empty_html = "<p>비교 가능한 지표 없음</p>"
        empty_text = "비교 가능한 지표 없음"
        return empty_html, empty_text

    # HTML 테이블
    html_lines = ['<table style="width:100%;border-collapse:collapse;margin:16px 0;">']
    html_lines.append(
        '<tr style="background-color:#f3f4f6;border-bottom:2px solid #d1d5db;">'
        '<th style="padding:12px;text-align:left;font-weight:600;">지표</th>'
        '<th style="padding:12px;text-align:right;font-weight:600;">당월</th>'
        '<th style="padding:12px;text-align:right;font-weight:600;">전월</th>'
        '<th style="padding:12px;text-align:right;font-weight:600;">변화</th>'
        '</tr>'
    )

    text_lines = ["| 지표 | 당월 | 전월 | 변화 |"]
    text_lines.append("|---|---|---|---|")

    for row, _threshold in top_rows:
        지표명 = row.get("지표명", "확인불가")
        당월_val = row.get("당월")
        전월_val = row.get("전월")

        유형 = row.get("유형", "")
        당월_text = phrasing.fmt_value(당월_val, 유형, 지표명) if not _is_missing(당월_val) else "—"
        전월_text = phrasing.fmt_value(전월_val, 유형, 지표명) if not _is_missing(전월_val) else "—"
        변화_text = phrasing.fmt_change(row)

        # HTML
        html_lines.append(
            f'<tr style="border-bottom:1px solid #e5e7eb;">'
            f'<td style="padding:12px;text-align:left;">{지표명}</td>'
            f'<td style="padding:12px;text-align:right;">{당월_text}</td>'
            f'<td style="padding:12px;text-align:right;">{전월_text}</td>'
            f'<td style="padding:12px;text-align:right;">{변화_text}</td>'
            f'</tr>'
        )

        # 텍스트
        text_lines.append(f"| {지표명} | {당월_text} | {전월_text} | {변화_text} |")

    html_lines.append("</table>")

    html_table = "\n".join(html_lines)
    text_table = "\n".join(text_lines)

    return html_table, text_table


def _mom_change_list(comparison_df: pd.DataFrame, metrics_catalog: dict, validation: dict) -> tuple[str, str]:
    """전월 대비 변동이 큰 지표 목록을 HTML과 텍스트로 생성한다."""
    mom_warnings = report._mom_warning_rows(validation)

    if not mom_warnings:
        empty_html = "<p>해당 지표 없음</p>"
        empty_text = "해당 지표 없음"
        return empty_html, empty_text

    html_lines = ['<ul style="margin:8px 0;">']
    text_lines = []

    for row in mom_warnings:
        entry = metrics_catalog.get(row["대상지표"], {})
        지표명 = entry.get("지표명", row["대상지표"])
        상세 = row.get("상세", "")

        html_lines.append(f'<li><strong>{지표명}</strong> — {상세}</li>')
        text_lines.append(f"- {지표명} — {상세}")

    html_lines.append("</ul>")

    html_list = "\n".join(html_lines)
    text_list = "\n".join(text_lines)

    return html_list, text_list


def _extract_section_7_titles(report_md: str) -> list[str]:
    """리포트 마크다운에서 7장 (한계)의 소절 제목들을 추출한다.

    "## 7. 한계" 이후 다음 "##" (또는 파일 끝)까지의 "###" 제목들을 찾는다.
    """
    lines = report_md.split("\n")
    in_section_7 = False
    titles = []

    for line in lines:
        if line.startswith("## 7. "):
            in_section_7 = True
            continue

        if in_section_7:
            if line.startswith("## "):  # 다음 섹션 시작
                break
            if line.startswith("### "):
                title = line.replace("### ", "").strip()
                if title:
                    titles.append(title)

    return titles


def _validation_summary(validation: dict) -> tuple[str, str]:
    """검증 요약을 HTML과 텍스트로 생성한다."""
    전체판정 = validation.get("전체판정", "확인불가")
    차단수 = validation.get("차단수", 0)
    경고수 = validation.get("경고수", 0)

    html_lines = [
        "<div style='margin:16px 0;padding:12px;background-color:#f9fafb;border-left:4px solid #6b7280;'>",
        f"<p><strong>전체 판정:</strong> {전체판정}</p>",
        f"<p><strong>차단:</strong> {차단수}건 / <strong>경고:</strong> {경고수}건</p>",
        "</div>",
    ]

    text_lines = [
        f"전체 판정: {전체판정}",
        f"차단: {차단수}건 / 경고: {경고수}건",
    ]

    return "\n".join(html_lines), "\n".join(text_lines)


def _limitations_summary(report_md: str) -> tuple[str, str]:
    """한계 요약을 HTML과 텍스트로 생성한다.

    7장의 소절 제목들을 "다음 사항이 자동 검증에서 제외되었습니다:"로 나열한다.
    """
    titles = _extract_section_7_titles(report_md)

    if not titles:
        empty_html = "<p>자동 검증 한계 정보 없음</p>"
        empty_text = "자동 검증 한계 정보 없음"
        return empty_html, empty_text

    html_lines = [
        "<div style='margin:16px 0;padding:12px;background-color:#fef3c7;border-left:4px solid #f59e0b;'>",
        "<p>다음 사항이 이번 검증에서 제외되었습니다:</p>",
        "<ul>",
    ]
    text_lines = [
        "다음 사항이 이번 검증에서 제외되었습니다:",
    ]

    for title in titles:
        html_lines.append(f"<li>{title}</li>")
        text_lines.append(f"- {title}")

    html_lines.extend(["</ul>", "</div>"])

    return "\n".join(html_lines), "\n".join(text_lines)


def _build_html_body(run_context: dict, validation: dict, report_md: str, report_result: dict) -> str:
    """HTML 본문을 구성한다."""
    기간 = report._format_period(run_context.get("기간"))
    생성일시 = run_context.get("생성일시") or run_context.get("run_log", {}).get("확인_완료_시각", "확인불가")

    metrics_catalog = run_context.get("metrics_catalog", {})
    comparison_df = run_context.get("comparison")

    # 각 섹션 생성
    core_table_html, _ = _core_metrics_table(comparison_df, metrics_catalog, n=6)
    mom_list_html, _ = _mom_change_list(comparison_df, metrics_catalog, validation)
    validation_html, _ = _validation_summary(validation)
    limitations_html, _ = _limitations_summary(report_md)

    # 첨부 안내
    run_dir = run_context.get("run_dir")
    attachments = _format_attachment_list(Path(run_dir)) if run_dir else []
    attachment_list_html = (
        "<p style='margin:8px 0;'><strong>첨부 파일:</strong></p>"
        "<ul style='margin:8px 0;'>"
    )
    for att in attachments:
        attachment_list_html += f"<li>{att['filename']} ({_format_size(att['size'])})</li>"
    attachment_list_html += "</ul>"

    # 카탈로그 버전
    meta = metrics_catalog.get("_meta", {})
    catalog_info = f"카탈로그: {meta.get('생성일시', '확인불가')} (지표 {meta.get('항목_개수', '확인불가')}개)"

    body = f"""<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; line-height: 1.6; color: #333; margin: 0; padding: 20px; }}
        h1, h2 {{ color: #1f2937; margin-top: 20px; margin-bottom: 10px; }}
        h2 {{ border-bottom: 2px solid #e5e7eb; padding-bottom: 8px; }}
        p {{ margin: 10px 0; }}
        ul {{ margin: 10px 0; padding-left: 20px; }}
        li {{ margin: 6px 0; }}
        table {{ width: 100%; border-collapse: collapse; margin: 16px 0; }}
        th, td {{ padding: 12px; text-align: left; border-bottom: 1px solid #e5e7eb; }}
        th {{ background-color: #f3f4f6; font-weight: 600; }}
        .info-box {{ margin: 16px 0; padding: 12px; background-color: #f9fafb; border-left: 4px solid #6b7280; }}
        .footer {{ font-size: 0.85em; color: #6b7280; margin-top: 30px; padding-top: 20px; border-top: 1px solid #e5e7eb; }}
    </style>
</head>
<body>
    <h1>월간 지표 리포트</h1>

    <div class="info-box">
        <p><strong>대상 기간:</strong> {기간}</p>
        <p><strong>생성일시:</strong> {생성일시}</p>
    </div>

    <h2>1. 핵심 지표 (당월 / 전월 / 변화율)</h2>
    {core_table_html}

    <h2>2. 전월 대비 변동이 큰 지표</h2>
    {mom_list_html}

    <h2>3. 검증 결과</h2>
    {validation_html}

    <h2>4. 자동 검증의 한계</h2>
    {limitations_html}

    <h2>5. 첨부 파일</h2>
    {attachment_list_html}

    <div class="footer">
        <p><strong>생성 도구:</strong> auto-report</p>
        <p><strong>{catalog_info}</strong></p>
        <p>자세한 내용은 첨부된 리포트를 참조하세요.</p>
    </div>
</body>
</html>
"""

    return body


def _build_text_body(run_context: dict, validation: dict, report_md: str, report_result: dict) -> str:
    """텍스트 본문을 구성한다 (HTML 미지원 클라이언트용)."""
    기간 = report._format_period(run_context.get("기간"))
    생성일시 = run_context.get("생성일시") or run_context.get("run_log", {}).get("확인_완료_시각", "확인불가")

    metrics_catalog = run_context.get("metrics_catalog", {})
    comparison_df = run_context.get("comparison")

    # 각 섹션 생성
    _, core_table_text = _core_metrics_table(comparison_df, metrics_catalog, n=6)
    _, mom_list_text = _mom_change_list(comparison_df, metrics_catalog, validation)
    _, validation_text = _validation_summary(validation)
    _, limitations_text = _limitations_summary(report_md)

    # 첨부 안내
    attachments = _format_attachment_list(Path(run_context.get("run_dir", "")))
    attachment_list = "첨부 파일:\n"
    for att in attachments:
        attachment_list += f"  - {att['filename']} ({_format_size(att['size'])})\n"

    # 카탈로그 버전
    meta = metrics_catalog.get("_meta", {})
    catalog_info = f"카탈로그: {meta.get('생성일시', '확인불가')} (지표 {meta.get('항목_개수', '확인불가')}개)"

    body = f"""월간 지표 리포트

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
기본 정보
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

대상 기간: {기간}
생성일시: {생성일시}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
1. 핵심 지표 (당월 / 전월 / 변화율)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{core_table_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
2. 전월 대비 변동이 큰 지표
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{mom_list_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
3. 검증 결과
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{validation_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
4. 자동 검증의 한계
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{limitations_text}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
5. 첨부 파일
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

{attachment_list}

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
생성 정보
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

생성 도구: auto-report
{catalog_info}

자세한 내용은 첨부된 리포트를 참조하세요.
"""

    return body


def build_email(run_context: dict, report_md: str, report_result: dict | None = None) -> dict:
    """이메일 초안을 생성한다.

    Args:
        run_context: 실행 컨텍스트 dict
            필수: 기간, 생성일시, comparison, validation, metrics_catalog, run_log, run_dir
        report_md: 최종 마크다운 리포트 본문 (8장 구조)
        report_result: build_report() 반환값 (남은_장 정보용)

    Returns:
        {
            "subject": 제목,
            "to": 수신자 목록,
            "from": 발신자,
            "body_html": HTML 본문,
            "body_text": 텍스트 본문,
            "attachments": [{"filename": ..., "path": ..., "size": ...}, ...],
        }
    """
    if report_result is None:
        report_result = {"남은_장": []}

    validation = run_context.get("validation", {})

    # 제목
    subject = _build_subject(run_context, validation, report_result)

    # 수신자·발신자
    to = config.EMAIL_TO
    from_ = config.EMAIL_FROM

    # 본문
    body_html = _build_html_body(run_context, validation, report_md, report_result)
    body_text = _build_text_body(run_context, validation, report_md, report_result)

    # 첨부 목록
    run_dir = run_context.get("run_dir")
    if run_dir:
        attachments = _format_attachment_list(Path(run_dir))
    else:
        attachments = []

    return {
        "subject": subject,
        "to": to,
        "from": from_,
        "body_html": body_html,
        "body_text": body_text,
        "attachments": attachments,
    }
