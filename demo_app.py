"""읽기 전용 배포 데모. demo_snapshot/에 미리 만들어 둔 스냅샷만 읽는다.

BigQuery에 연결하지 않는다 — Streamlit Cloud 배포 환경에 서비스 계정 키를
두지 않기 위해서다(README.md "배포" 절). 새 파일 업로드·실시간 계산은
지원하지 않는다. 전체 8단계 파이프라인을 쓰려면 로컬에서
`streamlit run app.py`를 실행한다.

스냅샷은 scripts/build_snapshot.py가 로컬(BigQuery 접근 가능한 환경)에서
만든 뒤 demo_snapshot/에 커밋해 둔 것이다 — .githooks/pre-push가 git push
전에 스냅샷이 최신인지 자동으로 확인한다.

report.py·phrasing.py만 재사용한다(app.py와 달리 pipeline.calculate를
import하지 않는다) — 이 두 모듈은 BigQuery에 의존하지 않으므로, 이 파일이
배포 환경에서 google-cloud-bigquery 클라이언트를 만들 일 자체가 없다.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from pipeline import phrasing, report

SNAPSHOT_DIR = Path(__file__).resolve().parent / "demo_snapshot"
CATALOG_PATH = Path(__file__).resolve().parent / "catalog" / "metrics_catalog.json"

st.set_page_config(page_title="월간 리포트 자동화 — 읽기 전용 데모", layout="wide")


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _load_snapshot() -> dict | None:
    required = ["run_log.json", "metrics.csv", "report.md"]
    if not all((SNAPSHOT_DIR / f).exists() for f in required):
        return None

    run_log = _load_json(SNAPSHOT_DIR / "run_log.json")
    metrics_df = pd.read_csv(SNAPSHOT_DIR / "metrics.csv")

    comparison_path = SNAPSHOT_DIR / "comparison.csv"
    comparison_df = pd.read_csv(comparison_path) if comparison_path.exists() else None

    validation = _load_json(SNAPSHOT_DIR / "validation.json")
    metrics_catalog = _load_json(CATALOG_PATH)
    report_md = (SNAPSHOT_DIR / "report.md").read_text(encoding="utf-8")

    email_meta = _load_json(SNAPSHOT_DIR / "email_draft.json") or None
    email_html_path = SNAPSHOT_DIR / "email_draft.html"
    email_html = email_html_path.read_text(encoding="utf-8") if email_html_path.exists() else None

    return {
        "run_log": run_log,
        "metrics": metrics_df,
        "comparison": comparison_df,
        "validation": validation,
        "metrics_catalog": metrics_catalog,
        "report_md": report_md,
        "email_meta": email_meta,
        "email_html": email_html,
    }


st.title("월간 리포트 자동화 — 읽기 전용 데모")
st.info(
    "이 페이지는 미리 계산해 둔 스냅샷만 보여줍니다. 새 파일 업로드·실시간 BigQuery 계산은 "
    "지원하지 않습니다. 전체 8단계 파이프라인은 로컬에서 `streamlit run app.py`로 실행하세요."
)

snapshot = _load_snapshot()
if snapshot is None:
    st.warning(f"스냅샷이 없습니다 — `{SNAPSHOT_DIR}`. `python scripts/build_snapshot.py`를 먼저 실행하세요.")
    st.stop()

run_log = snapshot["run_log"]
기간 = run_log.get("기간") or {}
기간_text = f"{기간.get('시작')} ~ {기간.get('종료')}" if 기간.get("시작") else "확인 불가"
validation = snapshot["validation"]

c1, c2, c3 = st.columns(3)
c1.metric("대상 기간", 기간_text)
c2.metric("계산 지표", f"{len(run_log.get('계산_대상_지표', []))}종")
c3.metric("검증 판정", validation.get("전체판정", "확인 불가"))
st.caption(f"스냅샷 생성 시각: {run_log.get('확정_시각', '확인 불가')}")

st.divider()

tab_dashboard, tab_report, tab_email = st.tabs(["지표 요약", "리포트", "이메일 초안"])

with tab_dashboard:
    comparison_df = snapshot["comparison"]
    metrics_catalog = snapshot["metrics_catalog"]
    if comparison_df is not None and not comparison_df.empty:
        top_rows = report._top_changed_rows(comparison_df, metrics_catalog, n=8)
        rows = []
        for row, _threshold in top_rows:
            지표명 = row.get("지표명")
            유형 = row.get("유형")
            전월 = row.get("전월")
            rows.append(
                {
                    "지표": 지표명,
                    "당월": phrasing.fmt_value(row.get("당월"), 유형, 지표명),
                    "전월": phrasing.fmt_value(전월, 유형, 지표명) if pd.notna(전월) else "-",
                    "변화": phrasing.fmt_change(row),
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    else:
        st.caption("전월 대비 비교 데이터가 없습니다.")

with tab_report:
    st.markdown(snapshot["report_md"])
    report_pdf_path = SNAPSHOT_DIR / "report.pdf"
    if report_pdf_path.exists():
        st.download_button(
            "report.pdf 다운로드",
            data=report_pdf_path.read_bytes(),
            file_name="report.pdf",
            mime="application/pdf",
        )

with tab_email:
    email_meta = snapshot["email_meta"]
    email_html = snapshot["email_html"]
    if email_meta and email_html:
        st.markdown(f"**제목:** {email_meta['subject']}")
        st.markdown(f"**수신:** {', '.join(email_meta['to'])}  \n**발신:** {email_meta['from']}")
        st.iframe(email_html, height=500)
    else:
        st.caption("이메일 초안 스냅샷이 없습니다.")
