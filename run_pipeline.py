"""명령줄에서 1~7단계를 실행하는 스크립트. CLAUDE.md 5절의 설계 결정을 따른다.

app.py(Streamlit)의 게이트·계산·검증·리포트·이메일 로직을 그대로 재사용한다 —
지표별 하드코딩 SQL을 만들지 않듯, 이 스크립트도 파이프라인 로직을 다시
구현하지 않고 pipeline/*.py의 함수를 그대로 호출한다.

CLAUDE.md 2절의 3개 승인 게이트 중 CLI가 대신할 수 있는 것은 2단계(유효구간
확장 승인, --approve-extension으로 명시적으로만 받는다)뿐이다. 5단계("내용·
검증 결과 확인")는 사람이 대시보드를 눈으로 보고 판단하는 게이트라 CLI에는
화면 자체가 없다 — 그래서 이 스크립트는 3단계 검증에 차단이 없으면 그대로
6·7단계로 진행하고, run_log.json에 5단계 확인 필드는 남기지 않는다(실제로
확인하지 않았다는 사실을 조용히 지어내지 않는다). 8단계(발송 확정)는 CLI로
할 수 없다 — 이 스크립트가 하는 일은 이메일 초안까지다.

사용법:
    python run_pipeline.py --file usage_history_2025-01.csv
    python run_pipeline.py --file xxx.csv --approve-extension
    python run_pipeline.py --file xxx.csv --month 2025-01
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

import config
from pipeline import calculate, compare, email_draft, profile, report, validate

# Windows 콘솔 기본 코드페이지(cp949)로 stdout이 열리면 한글 로그 출력이
# UnicodeEncodeError로 죽는다(git 훅처럼 PYTHONIOENCODING이 안 잡힌 셸에서
# 실행될 때 실제로 겪었다). 호출 환경과 무관하게 항상 UTF-8로 내보낸다 —
# reconfigure를 지원하지 않는 스트림(예: 이미 다른 인코딩으로 감싸진 파일)일
# 수도 있어 실패해도 조용히 넘어간다.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def _log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}")


def _load_csv(path: Path) -> pd.DataFrame:
    """app.py의 load_csv와 같은 인코딩 순서(utf-8-sig 우선, cp949 재시도)를 쓴다."""
    try:
        return pd.read_csv(path, encoding="utf-8-sig")
    except UnicodeDecodeError:
        return pd.read_csv(path, encoding="cp949")


def _load_catalog(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _new_run_dir(output_dir: Path) -> Path:
    """app.py의 _new_run_dir과 같은 규칙(run_YYYYMMDD_HHMM, 충돌 시 숫자 접미사)을 쓴다."""
    now = datetime.now()
    base_name = f"run_{now:%Y%m%d_%H%M}"
    run_dir = output_dir / base_name
    suffix = 2
    while run_dir.exists():
        run_dir = output_dir / f"{base_name}_{suffix}"
        suffix += 1
    run_dir.mkdir(parents=True)
    return run_dir


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="auto-report 1~7단계 CLI 실행 (8단계 발송 확정은 화면에서 진행)")
    parser.add_argument("--file", required=True, help="업로드할 CSV 경로")
    parser.add_argument("--month", help="대상 기간(YYYY-MM). 생략하면 파일에서 자동 판정")
    parser.add_argument("--approve-extension", action="store_true", help="유효구간 확장을 승인")
    parser.add_argument("--output-dir", help="run 폴더를 만들 위치 (기본 outputs/)")
    parser.add_argument("--skip-pdf", action="store_true", help="PDF 생성 생략")
    parser.add_argument(
        "--as-of",
        help=(
            "확정 시각·생성일시를 이 값으로 고정한다(예: 2025-01-01T00:00:00). "
            "생략하면 항상 현재 시각을 쓴다 — scripts/build_snapshot.py처럼 같은 "
            "입력으로 다시 실행해도 산출물이 바이트 단위로 같아야 할 때만 쓴다."
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    file_path = Path(args.file)
    if not file_path.exists():
        _log(f"오류: 파일을 찾을 수 없습니다 — {file_path}")
        return 2

    output_dir = Path(args.output_dir) if args.output_dir else config.OUTPUTS_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    # ── 1단계: 파일 읽기 ──────────────────────────────────────
    _log("1단계 — 파일 읽기")
    try:
        df = _load_csv(file_path)
    except Exception as e:
        _log(f"오류: 파일을 읽지 못했습니다 — {e}")
        return 2
    _log(f"  {file_path.name} — {len(df)}행 {len(df.columns)}열")

    metrics_catalog = _load_catalog(config.METRICS_CATALOG_PATH)
    schema_catalog = _load_catalog(config.SCHEMA_CATALOG_PATH)
    insights_catalog = _load_catalog(config.INSIGHTS_CATALOG_PATH)
    if not metrics_catalog or not schema_catalog:
        _log("오류: 카탈로그를 읽지 못했습니다. catalog/export_catalog.py를 먼저 실행하세요.")
        return 2

    # ── 2단계: 스키마 판정 ────────────────────────────────────
    _log("2단계 — 스키마 판정")
    table_result = profile.judge_table(df, schema_catalog)
    if not table_result["판정_가능"]:
        _log(
            f"중단: 스키마가 어느 원천 테이블과도 맞지 않습니다 "
            f"(최고 일치 테이블: {table_result['테이블명']}, 일치율 {table_result['일치율']:.0%})"
        )
        if table_result["누락_컬럼"]:
            _log(f"  누락 컬럼: {', '.join(table_result['누락_컬럼'])}")
        return 2

    table_name = table_result["테이블명"]
    _log(f"  판정 테이블: {table_name} (일치율 {table_result['일치율']:.0%})")

    table_info = schema_catalog.get(table_name, {})
    prof = profile.profile_data(df, table_info)

    if args.month:
        period = (args.month, args.month)
    elif prof["기간_컬럼"]:
        primary = next((c for c in prof["기간_컬럼"] if c["컬럼"] == "year_month"), prof["기간_컬럼"][0])
        period = (primary["최소"], primary["최대"])
    else:
        _log("오류: 기간을 판정할 수 없습니다. --month로 지정하세요.")
        return 2
    _log(f"  대상 기간: {period[0]} ~ {period[1]}")

    # ── 2단계: 지표 판정 + 유효구간 확장 게이트 ─────────────────
    metric_results = profile.judge_metrics(table_name, period, metrics_catalog, missing_columns=table_result["누락_컬럼"])
    relevant = [r for r in metric_results if r["상태"] != "이 파일과 무관"]
    computable = [r for r in relevant if r["상태"] != "판정 불가"]
    impossible = [r for r in relevant if r["상태"] == "판정 불가"]
    need_extension = [r for r in relevant if r["상태"] == "유효구간 확장 필요"]

    if need_extension and not args.approve_extension:
        _log("중단: 유효구간 확장이 필요한 지표가 있습니다. --approve-extension 없이는 진행할 수 없습니다.")
        for r in need_extension:
            _log(f"  - {r['지표명']} (`{r['metric_id']}`) — {r['이유']}")
        return 2

    if not computable:
        _log("중단: 계산 가능한 지표가 없습니다.")
        return 2

    _log(f"  계산 대상 {len(computable)}종 (그중 유효구간 확장 {len(need_extension)}종, 계산불가 {len(impossible)}종)")

    # ── run 폴더 + run_log.json (게이트 확정 기록) ───────────────
    run_dir = _new_run_dir(output_dir)
    _log(f"  run 폴더: {run_dir}")
    (run_dir / file_path.name).write_bytes(file_path.read_bytes())

    confirmed_at = args.as_of or datetime.now().isoformat(timespec="seconds")
    target_metrics = [{"metric_id": r["metric_id"], "지표명": r["지표명"], "상태": r["상태"]} for r in computable]
    excluded_metrics = [{"metric_id": r["metric_id"], "지표명": r["지표명"], "이유": r["이유"]} for r in impossible]
    partial_metrics = [
        {"metric_id": r["metric_id"], "지표명": r["지표명"], "원천": r["원천"]}
        for r in computable
        if r["부분갱신여부"]
    ]

    run_log = {
        "파일명": file_path.name,
        "행수": prof["행수"],
        "판정_테이블": table_name,
        "기간": {"시작": period[0], "종료": period[1]},
        "카탈로그_생성일시": metrics_catalog.get("_meta", {}).get("생성일시"),
        "계산_대상_지표": target_metrics,
        "계산불가_지표": excluded_metrics,
        "유효구간_확장": {
            "필요여부": bool(need_extension),
            "승인여부": args.approve_extension if need_extension else None,
            "승인시각": confirmed_at if (need_extension and args.approve_extension) else None,
            # CLI에서 승인했다는 사실을 화면 승인과 구분해서 남긴다.
            "승인_경로": "CLI(--approve-extension)" if (need_extension and args.approve_extension) else None,
        },
        "부분_갱신_지표": partial_metrics,
        "확정_시각": confirmed_at,
        "실행_방식": "CLI(run_pipeline.py)",
    }
    (run_dir / "run_log.json").write_text(json.dumps(run_log, ensure_ascii=False, indent=2), encoding="utf-8")

    # ── 2단계: 스테이징 적재 + 지표 계산 ──────────────────────────
    _log("  BigQuery 연결 중...")
    try:
        client = calculate.get_bq_client()
    except Exception as e:
        _log(f"오류: BigQuery 연결 실패 — {e}")
        return 2

    _log("  스테이징 적재 중...")
    try:
        calculate.load_staging(df, table_name, client)
    except Exception as e:
        _log(f"오류: 스테이징 적재 실패 — {e}")
        return 2

    _log("  지표 계산 중...")
    staging_map = {table_name: f"{config.STAGING_PREFIX}{table_name}"}
    metrics_to_run = [m for k, m in metrics_catalog.items() if k != "_meta"]
    override = bool(need_extension)
    try:
        metrics_df = calculate.calculate(metrics_to_run, period, staging_map, client, override)
    except Exception as e:
        _log(f"오류: 지표 계산 실패 — {e}")
        return 2
    metrics_df.to_csv(run_dir / "metrics.csv", index=False, encoding="utf-8-sig")
    _log(f"  계산 완료 — {metrics_df['metric_id'].nunique()}개 지표")

    # 전월 비교 — 실패해도 파이프라인 전체를 막지 않는다(app.py와 같은 원칙).
    target_ids = [m["metric_id"] for m in target_metrics]
    comparison_df = pd.DataFrame(
        columns=["metric_id", "지표명", "유형", "당월", "전월", "절대변화", "상대변화율", "퍼센트포인트변화", "비교상태"]
    )
    try:
        current_month = metrics_df["month"].max()
        prev_month = compare.previous_month(current_month)
        _log(f"  전월({prev_month}) 비교 중...")
        current_slice = metrics_df[(metrics_df["month"] == current_month) & (metrics_df["metric_id"].isin(target_ids))]
        previous_df = compare.calc_previous(target_ids, prev_month, client)
        comparison_df = compare.compare(current_slice, previous_df)
        comparison_df.to_csv(run_dir / "comparison.csv", index=False, encoding="utf-8-sig")
    except Exception as e:
        _log(f"  경고: 전월 비교 실패 — {e} (검증·리포트는 전월 비교 없이 계속 진행)")

    # ── 3단계: 검증 ───────────────────────────────────────────
    _log("3단계 — 검증 실행")
    try:
        validation = validate.validate_all(metrics_df, comparison_df, metrics_catalog, override, threshold=config.MOM_THRESHOLD)
    except Exception as e:
        _log(f"오류: 검증 실패 — {e}")
        return 2
    (run_dir / "validation.json").write_text(
        json.dumps(validation, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    # app.py의 _scope_validation과 같은 기준으로, 이번 실행의 계산 대상 지표
    # 범위에서만 차단 여부를 판단한다 — 대상이 아닌 의존 지표의 차단 때문에
    # 사용자가 요청하지도 않은 지표로 CLI가 멈추면 안 된다.
    target_id_set = set(target_ids)
    scoped_items = [r for r in validation["항목별_결과"] if r["대상지표"] is None or r["대상지표"] in target_id_set]
    차단_items = [r for r in scoped_items if r["판정"] == "차단"]
    경고_items = [r for r in scoped_items if r["판정"] == "경고"]

    _log(f"  전체판정(계산 대상 범위): 차단 {len(차단_items)}건, 경고 {len(경고_items)}건")

    if 차단_items:
        _log("중단: 검증 차단 항목이 있습니다.")
        for r in 차단_items:
            _log(f"  - [{r['검증명']}] {r['대상지표']} — {r['상세']}")
        return 1

    # ── 6단계: 리포트 생성 ────────────────────────────────────
    _log("6단계 — 리포트 생성")
    run_context = {
        "파일명": file_path.name,
        "판정_테이블": table_name,
        "기간": f"{period[0]} ~ {period[1]}",
        "행수": prof["행수"],
        "metrics": metrics_df,
        "comparison": comparison_df,
        "validation": validation,
        "metrics_catalog": metrics_catalog,
        "schema_catalog": schema_catalog,
        "insights_catalog": insights_catalog,
        "run_log": run_log,
        "생성일시": args.as_of or datetime.now().isoformat(timespec="seconds"),
        "run_dir": str(run_dir),
    }
    report_result = report.build_report(run_context)
    (run_dir / "report.md").write_text(report_result["markdown"], encoding="utf-8")
    _log(f"  리포트 생성 완료 — 병합된 장 {report_result['치환된_장']}, 미작성 장 {report_result['남은_장']}")
    for w in report_result.get("경고", []):
        _log(f"  경고: {w}")

    if args.skip_pdf:
        _log("  PDF 생성 생략 (--skip-pdf)")
    else:
        try:
            pdf_creation_date = datetime.fromisoformat(args.as_of) if args.as_of else None
            pdf_bytes = report.build_pdf(report_result["markdown"], creation_date=pdf_creation_date)
            (run_dir / "report.pdf").write_bytes(pdf_bytes)
            _log(f"  PDF 생성 완료 — report.pdf ({len(pdf_bytes):,} bytes)")
        except FileNotFoundError as e:
            _log(f"  경고: PDF 생성 생략 — {e}")

    # ── 7단계: 이메일 초안 생성 ────────────────────────────────
    _log("7단계 — 이메일 초안 생성")
    email = email_draft.build_email(run_context, report_result["markdown"], report_result)
    (run_dir / "email_draft.html").write_text(email["body_html"], encoding="utf-8")
    (run_dir / "email_draft.txt").write_text(email["body_text"], encoding="utf-8")
    email_meta = {k: v for k, v in email.items() if k not in ("body_html", "body_text")}
    (run_dir / "email_draft.json").write_text(json.dumps(email_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _log(f"  제목: {email['subject']}")

    # ── 8단계는 하지 않는다 ────────────────────────────────────
    _log("")
    _log("이메일 초안이 준비되었습니다. 발송 확정은 화면에서 진행하세요:")
    _log(f"  streamlit run app.py  (run 폴더: {run_dir})")

    _log("")
    _log("=== 요약 ===")
    _log(f"계산 지표 수: {len(target_metrics)}")
    _log(f"검증 판정(계산 대상 범위): 차단 {len(차단_items)}건, 경고 {len(경고_items)}건")
    _log(f"미작성 장: {len(report_result['남은_장'])}개 {report_result['남은_장']}")
    _log(f"run 폴더: {run_dir}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
