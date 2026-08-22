"""같은 파일이 같은 결과를 내는지 검증한다 (CLAUDE.md 5-5절: 재현성).

pytest로도, 단독 스크립트로도 돌아간다:
    python -m pytest tests/ -v
    python tests/test_reproducible.py

[테스트 1] 계산 재현성 — calculate.calculate()를 같은 입력으로 두 번 돌려
           metrics DataFrame의 value가 (계산 시각·run 폴더 경로를 뺀 채로) 일치하는지
[테스트 2] 리포트 재현성 — report.build_report()를 같은 run_context로 두 번 돌려
           "생성일시" 줄을 뺀 나머지 텍스트가 동일한지 (다르면 difflib로 위치 출력)
[테스트 3] 현재 시각 의존성 검사 — pipeline/ 코드에서 datetime.now()·date.today()·
           time.time() 호출을 찾아, 계산 로직(calculate.py·compare.py)에 있으면 실패
[테스트 4] 정렬 안정성 — 계산 결과의 행 순서(정렬하지 않은 원래 순서)가
           두 번의 실행에서 같은지 — 다르면 정렬 기준이 코드에 없다는 뜻

테스트 1·2·4는 BigQuery 연결·카탈로그·기존 run 산출물이 필요하다. 실행 환경에
그것들이 없으면(자격증명 없음, catalog/export_catalog.py 미실행 등) 이 리포지토리
자체의 로직 결함이 아니므로 FAIL이 아니라 SKIP으로 처리한다.
"""

from __future__ import annotations

import difflib
import json
import math
import re
import sys
import time
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from pipeline import calculate, profile, report  # noqa: E402


# ── 공통 헬퍼 ────────────────────────────────────────────────────

def _load_catalog(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _find_sample_csv() -> Path | None:
    """outputs/run_*/에 남아 있는 원본 CSV 중 하나를 재현성 테스트 입력으로
    재사용한다. 별도 픽스처 파일을 두지 않는 이유: 실제 파이프라인이 실제로
    다뤘던 파일이라야 이 테스트가 진짜 경로를 검증한 것이 된다.
    """
    if not config.OUTPUTS_DIR.is_dir():
        return None
    candidates = sorted(config.OUTPUTS_DIR.glob("run_*/usage_history_*.csv"))
    return candidates[0] if candidates else None


def _find_run_dir_with_report() -> Path | None:
    """report.md·run_log.json·metrics.csv가 모두 있는 run 폴더를 하나 찾는다.
    리포트 재현성 테스트는 BigQuery 없이 기존 산출물만으로 돈다.
    """
    if not config.OUTPUTS_DIR.is_dir():
        return None
    for d in sorted(config.OUTPUTS_DIR.glob("run_*"), reverse=True):
        if (d / "report.md").exists() and (d / "run_log.json").exists() and (d / "metrics.csv").exists():
            return d
    return None


def _values_equal(a, b) -> bool:
    a_missing = a is None or (isinstance(a, float) and math.isnan(a))
    b_missing = b is None or (isinstance(b, float) and math.isnan(b))
    if a_missing and b_missing:
        return True
    if a_missing or b_missing:
        return False
    try:
        return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)
    except (TypeError, ValueError):
        return a == b


# ── 테스트 1·4가 공유하는 계산 픽스처 ─────────────────────────────

def _prepare_calc_fixture() -> tuple[dict | None, str | None]:
    """계산 재현성·정렬 안정성 테스트에 필요한 입력(카탈로그·스테이징 테이블·
    BigQuery 클라이언트)을 준비한다. 준비 중 하나라도 실패하면 (None, 이유)를
    돌려준다 — 호출자가 그 이유로 테스트를 SKIP 처리한다.
    """
    csv_path = _find_sample_csv()
    if csv_path is None:
        return None, "샘플 CSV(outputs/run_*/usage_history_*.csv)를 찾지 못했습니다. run_pipeline.py나 화면에서 먼저 한 번 실행하세요."

    metrics_catalog = _load_catalog(config.METRICS_CATALOG_PATH)
    schema_catalog = _load_catalog(config.SCHEMA_CATALOG_PATH)
    if not metrics_catalog or not schema_catalog:
        return None, "카탈로그를 읽지 못했습니다. catalog/export_catalog.py를 먼저 실행하세요."

    df = pd.read_csv(csv_path, encoding="utf-8-sig")
    table_result = profile.judge_table(df, schema_catalog)
    if not table_result["판정_가능"]:
        return None, f"샘플 CSV({csv_path.name})의 스키마를 판정하지 못했습니다."
    table_name = table_result["테이블명"]

    table_info = schema_catalog.get(table_name, {})
    prof = profile.profile_data(df, table_info)
    if not prof["기간_컬럼"]:
        return None, "샘플 CSV에서 기간 컬럼을 찾지 못했습니다."
    primary = next((c for c in prof["기간_컬럼"] if c["컬럼"] == "year_month"), prof["기간_컬럼"][0])
    period = (primary["최소"], primary["최대"])

    try:
        client = calculate.get_bq_client()
    except Exception as e:
        return None, f"BigQuery 연결 실패 — {e}"

    try:
        calculate.load_staging(df, table_name, client)
    except Exception as e:
        return None, f"스테이징 적재 실패 — {e}"

    metrics_to_run = [m for k, m in metrics_catalog.items() if k != "_meta"]
    staging_map = {table_name: f"{config.STAGING_PREFIX}{table_name}"}

    return {
        "metrics_to_run": metrics_to_run,
        "period": period,
        "staging_map": staging_map,
        "client": client,
    }, None


def _run_calculate_twice(fixture: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """override=True로 고정한다 — 재현성 검사가 묻는 것은 "같은 입력을 같은
    경로로 두 번 돌리면 같은가"이지, 유효구간 확장 승인 로직 자체의 정확성이
    아니다(그건 profile.judge_metrics·검증 3단계의 몫).
    """
    df1 = calculate.calculate(
        fixture["metrics_to_run"], fixture["period"], fixture["staging_map"], fixture["client"], override=True
    )
    df2 = calculate.calculate(
        fixture["metrics_to_run"], fixture["period"], fixture["staging_map"], fixture["client"], override=True
    )
    return df1, df2


# ── 테스트 1: 계산 재현성 ──────────────────────────────────────────

def check_calc_reproducibility(df1: pd.DataFrame, df2: pd.DataFrame) -> dict:
    """value 컬럼만 비교한다 — 계산 시각·run 폴더 경로는 metrics DataFrame 자체에
    담기지 않지만(계산 결과 값만 담는다), 혹시 모를 부가 컬럼이 섞여도 key_cols +
    value 외에는 애초에 비교 대상에 넣지 않는다.
    """
    key_cols = [c for c in ("metric_id", "month") if c in df1.columns]
    if "value" not in df1.columns or "value" not in df2.columns:
        return {"status": "FAIL", "detail": "metrics DataFrame에 value 컬럼이 없습니다."}

    s1 = df1[key_cols + ["value"]].sort_values(key_cols).reset_index(drop=True)
    s2 = df2[key_cols + ["value"]].sort_values(key_cols).reset_index(drop=True)

    merged = s1.merge(s2, on=key_cols, suffixes=("_1", "_2"), how="outer", indicator=True)
    only_one_side = merged[merged["_merge"] != "both"]
    if not only_one_side.empty:
        return {
            "status": "FAIL",
            "detail": f"두 실행의 (metric_id, month) 조합 자체가 달랐습니다:\n{only_one_side.to_string(index=False)}",
        }

    mismatched = merged[~merged.apply(lambda r: _values_equal(r["value_1"], r["value_2"]), axis=1)]
    if not mismatched.empty:
        return {
            "status": "FAIL",
            "detail": f"{len(mismatched)}개 지표의 value가 두 실행에서 달랐습니다:\n{mismatched.to_string(index=False)}",
        }
    return {"status": "PASS", "detail": f"{len(merged)}개 (metric_id, month) 조합 모두 일치"}


# ── 테스트 2: 리포트 재현성 ─────────────────────────────────────────

def _prepare_report_fixture() -> tuple[dict | None, str | None]:
    run_dir = _find_run_dir_with_report()
    if run_dir is None:
        return None, "report.md·run_log.json·metrics.csv가 모두 있는 run 폴더를 찾지 못했습니다."

    metrics_catalog = _load_catalog(config.METRICS_CATALOG_PATH)
    schema_catalog = _load_catalog(config.SCHEMA_CATALOG_PATH)
    if not metrics_catalog or not schema_catalog:
        return None, "카탈로그를 읽지 못했습니다. catalog/export_catalog.py를 먼저 실행하세요."
    insights_catalog = _load_catalog(config.INSIGHTS_CATALOG_PATH)

    run_log = json.loads((run_dir / "run_log.json").read_text(encoding="utf-8"))
    metrics_df = pd.read_csv(run_dir / "metrics.csv")

    comparison_path = run_dir / "comparison.csv"
    if comparison_path.exists():
        comparison_df = pd.read_csv(comparison_path)
    else:
        comparison_df = pd.DataFrame(
            columns=["metric_id", "지표명", "유형", "당월", "전월", "절대변화", "상대변화율", "퍼센트포인트변화", "비교상태"]
        )

    validation_path = run_dir / "validation.json"
    if validation_path.exists():
        validation = json.loads(validation_path.read_text(encoding="utf-8"))
    else:
        validation = {"전체판정": "확인 불가", "차단수": 0, "경고수": 0, "항목별_결과": [], "자동검증하지_않은_것": []}

    기간 = run_log.get("기간") or {}
    period = f"{기간.get('시작')} ~ {기간.get('종료')}" if 기간.get("시작") else None

    base_context = {
        "파일명": run_log.get("파일명"),
        "판정_테이블": run_log.get("판정_테이블"),
        "기간": period,
        "행수": run_log.get("행수"),
        "metrics": metrics_df,
        "comparison": comparison_df,
        "validation": validation,
        "metrics_catalog": metrics_catalog,
        "schema_catalog": schema_catalog,
        "insights_catalog": insights_catalog,
        "run_log": run_log,
    }
    return base_context, None


_GEN_TIME_RE = re.compile(r"^-\s*생성일시\s*:")


def check_report_reproducibility(base_context: dict) -> dict:
    """생성일시를 매번 datetime.now()로 다시 채워 두 번 실행한다(같은 값을 두 번
    넣으면 "생성일시를 빼서 같다"는 걸 증명하지 못한다 — 값이 실제로 달라야
    그 줄을 뺀 나머지가 정말 시각과 무관함을 보이는 것이다). 두 호출 사이에
    1초 넘게 쉬는 것도 같은 이유다(초 단위 타임스탬프가 실제로 달라지게).
    """
    ctx1 = dict(base_context, 생성일시=datetime.now().isoformat(timespec="microseconds"))
    result1 = report.build_report(ctx1)

    time.sleep(1.1)

    ctx2 = dict(base_context, 생성일시=datetime.now().isoformat(timespec="microseconds"))
    result2 = report.build_report(ctx2)

    lines1 = [ln for ln in result1["markdown"].splitlines() if not _GEN_TIME_RE.match(ln.strip())]
    lines2 = [ln for ln in result2["markdown"].splitlines() if not _GEN_TIME_RE.match(ln.strip())]

    if lines1 == lines2:
        return {"status": "PASS", "detail": "생성일시를 제외한 리포트 본문이 완전히 일치"}

    diff = list(difflib.unified_diff(lines1, lines2, fromfile="1차 실행", tofile="2차 실행", lineterm=""))
    return {"status": "FAIL", "detail": "리포트가 달랐습니다 (생성일시 줄 제외):\n" + "\n".join(diff)}


# ── 테스트 3: 현재 시각 의존성 검사 ──────────────────────────────────

_NOW_PATTERNS = [
    re.compile(r"\bdatetime\.now\s*\("),
    re.compile(r"\bdate\.today\s*\("),
    re.compile(r"\btime\.time\s*\("),
]

# 계산 로직 파일 — 여기서 현재 시각을 쓰면 같은 파일을 다른 날 계산했을 때
# 결과가 달라질 수 있다(CLAUDE.md 5-5절 위반). report.py의 "생성일시"·run_log의
# 실행 기록 타임스탬프처럼 "언제 만들었는지"를 기록만 하는 용도는 대상이 아니다.
_CALC_LOGIC_FILES = {"calculate.py", "compare.py"}


def scan_now_usage() -> list[dict]:
    """pipeline/ 아래 모든 .py 파일에서 현재 시각 호출 3종을 찾는다. 문자열·주석
    안에 있어도 걸러내지 않는다 — grep 수준의 문자 매칭으로 충분하다. 파서를
    정교하게 만들어 조용히 걸러내면 그 판단 기준이 코드에 쌓인다(CLAUDE.md 3절과
    같은 원칙: 애매하면 사람이 파일·줄번호를 보고 직접 판단한다).
    """
    pipeline_dir = config.PIPELINE_DIR
    findings = []
    for py_file in sorted(pipeline_dir.glob("*.py")):
        text = py_file.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if any(p.search(line) for p in _NOW_PATTERNS):
                findings.append(
                    {
                        "file": py_file.name,
                        "line": lineno,
                        "code": line.strip(),
                        "is_calc_logic": py_file.name in _CALC_LOGIC_FILES,
                    }
                )
    return findings


def check_no_now_in_calc_logic() -> dict:
    findings = scan_now_usage()
    calc_findings = [f for f in findings if f["is_calc_logic"]]

    lines = []
    for f in findings:
        tag = "FAIL 대상(계산 로직)" if f["is_calc_logic"] else "정보(기록용으로 추정)"
        lines.append(f"  [{tag}] {f['file']}:{f['line']} — {f['code']}")
    detail = "\n".join(lines) if lines else "datetime.now()/date.today()/time.time() 사용 없음"

    if calc_findings:
        return {"status": "FAIL", "detail": detail}
    return {"status": "PASS", "detail": detail}


# ── 테스트 4: 정렬 안정성 ──────────────────────────────────────────

def check_sort_stability(df1: pd.DataFrame, df2: pd.DataFrame) -> dict:
    """행 순서 자체(정렬하지 않은 원래 순서)가 두 실행에서 같은지 본다. 값 비교
    (테스트 1)와 달리 여기서는 sort_values를 쓰지 않는다 — "정렬해서 비교하면
    같다"는 이미 테스트 1이 확인했으니, 여기서 볼 것은 "정렬하지 않아도 순서가
    같은가"(코드에 명시적 정렬 기준이 있는가)이다.
    """
    key_cols = [c for c in ("metric_id", "month") if c in df1.columns]
    order1 = df1[key_cols].reset_index(drop=True)
    order2 = df2[key_cols].reset_index(drop=True)

    if len(order1) != len(order2):
        return {"status": "FAIL", "detail": f"행 수가 다릅니다: {len(order1)} vs {len(order2)}"}

    if order1.equals(order2):
        return {"status": "PASS", "detail": f"{len(order1)}행의 순서가 두 실행에서 동일"}

    diff_positions = [i for i in range(len(order1)) if tuple(order1.iloc[i]) != tuple(order2.iloc[i])]
    first = diff_positions[0]
    return {
        "status": "FAIL",
        "detail": (
            f"행 순서가 달랐습니다 ({len(diff_positions)}개 위치) — 정렬 기준이 없다는 뜻입니다.\n"
            f"첫 번째 위치 {first} — run1={tuple(order1.iloc[first])}, run2={tuple(order2.iloc[first])}"
        ),
    }


# ── pytest 진입점 ────────────────────────────────────────────────

@pytest.fixture(scope="module")
def calc_fixture():
    fixture, err = _prepare_calc_fixture()
    if fixture is None:
        pytest.skip(err)
    return fixture


@pytest.fixture(scope="module")
def calc_two_runs(calc_fixture):
    return _run_calculate_twice(calc_fixture)


@pytest.fixture(scope="module")
def report_fixture():
    base_context, err = _prepare_report_fixture()
    if base_context is None:
        pytest.skip(err)
    return base_context


def test_calc_reproducibility(calc_two_runs):
    df1, df2 = calc_two_runs
    result = check_calc_reproducibility(df1, df2)
    assert result["status"] == "PASS", result["detail"]


def test_report_reproducibility(report_fixture):
    result = check_report_reproducibility(report_fixture)
    assert result["status"] == "PASS", result["detail"]


def test_no_now_in_calc_logic():
    result = check_no_now_in_calc_logic()
    print("\n" + result["detail"])
    assert result["status"] == "PASS", result["detail"]


def test_sort_stability(calc_two_runs):
    df1, df2 = calc_two_runs
    result = check_sort_stability(df1, df2)
    assert result["status"] == "PASS", result["detail"]


# ── 단독 실행 진입점 ──────────────────────────────────────────────

def _print_result(name: str, result: dict) -> None:
    print(f"\n[{result['status']}] {name}")
    if result.get("detail"):
        print(result["detail"])


def main() -> int:
    print("=== tests/test_reproducible.py (standalone) ===")
    overall_ok = True

    # 테스트 3은 BigQuery·카탈로그 없이도 항상 돈다 — 먼저 실행한다.
    result3 = check_no_now_in_calc_logic()
    _print_result("테스트 3 — 현재 시각 의존성 검사", result3)
    if result3["status"] == "FAIL":
        overall_ok = False

    calc_fixture, err = _prepare_calc_fixture()
    if calc_fixture is None:
        print(f"\n[SKIP] 테스트 1 — 계산 재현성 ({err})")
        print(f"[SKIP] 테스트 4 — 정렬 안정성 ({err})")
    else:
        df1, df2 = _run_calculate_twice(calc_fixture)

        result1 = check_calc_reproducibility(df1, df2)
        _print_result("테스트 1 — 계산 재현성", result1)
        if result1["status"] == "FAIL":
            overall_ok = False

        result4 = check_sort_stability(df1, df2)
        _print_result("테스트 4 — 정렬 안정성", result4)
        if result4["status"] == "FAIL":
            overall_ok = False

    report_context, err2 = _prepare_report_fixture()
    if report_context is None:
        print(f"\n[SKIP] 테스트 2 — 리포트 재현성 ({err2})")
    else:
        result2 = check_report_reproducibility(report_context)
        _print_result("테스트 2 — 리포트 재현성", result2)
        if result2["status"] == "FAIL":
            overall_ok = False

    print("\n=== 결과:", "PASS" if overall_ok else "FAIL", "===")
    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
