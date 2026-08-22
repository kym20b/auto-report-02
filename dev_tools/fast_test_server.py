"""Claude 코드 검증 전용 — 실제 수업에서는 절대 쓰지 않는다.

pipeline/calculate.py는 지표 하나·달 하나마다 실제 BigQuery에 쿼리를 보낸다.
추이 차트(pipeline/charts.py의 build_trend)는 6개월 x 여러 지표를 반복
계산하느라 쿼리 수십 개가 순차로 나가고, 이게 느려지면(세션 내 반복 테스트로
인한 BigQuery 응답 지연 등) 화면 로직 하나 확인하는 데 몇 분씩 걸린다.

실제 학생 앞에서는 정확한 숫자가 필요하니 그대로 BigQuery를 써야 하지만,
Claude가 버튼 활성화·상태 배지·차트 렌더링 같은 "화면이 올바르게 반응하는가"만
확인할 때는 그 숫자가 진짜일 필요가 없다. 이 스크립트는 pipeline.calculate가
쓰는 BigQuery 클라이언트를 가짜로 바꿔치기한 다음 앱을 그대로 실행한다.

바뀌지 않는 것: 유효구간·최소표본·상태 우선순위 같은 판정 로직은 전부 실제
calculate.py 코드 그대로 돈다 — 이 판정들은 쿼리 결과가 아니라 카탈로그
메타데이터로 미리 갈리기 때문이다(calculate.py의 out_of_range 체크가
_run_scalar_query보다 먼저 실행됨). 오직 BigQuery 네트워크 왕복(query /
load_table_from_dataframe / get_table) 세 곳만 즉시 반환하는 가짜로 바뀐다.
같은 SQL 문자열은 항상 같은 가짜 값을 돌려주므로(해시 기반), 반복 실행해도
화면 숫자가 실행마다 흔들리지 않는다 — 진짜 재현성은 아니지만 "이번 실행
안에서는 일관됨" 정도는 유지된다.

사용법 (프로젝트 루트에서):
    python dev_tools/fast_test_server.py --port 8517

CLAUDE.md 8절의 폴더 구조에는 이 폴더가 없다 — 배포되는 앱의 일부가 아니라
검증 전용 도구라서 의도적으로 뺐다. 학생에게 보여주는 실제 실행은 항상
`streamlit run app.py`로 한다.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class _FakeQueryResult:
    def __init__(self, row: dict) -> None:
        self._row = row

    def result(self):
        return [self._row]


class _FakeLoadJob:
    def result(self) -> None:
        return None


class _FakeTable:
    def __init__(self, num_rows: int) -> None:
        self.num_rows = num_rows


class FakeBigQueryClient:
    """calculate.py가 실제로 쓰는 메서드 3개(query/load_table_from_dataframe/
    get_table)와 속성 1개(project)만 흉내 낸다. 그 이상은 구현하지 않는다 —
    이 클라이언트로 진짜 BigQuery 기능을 쓰려고 하면 바로 AttributeError가
    나야 한다(조용히 잘못된 결과를 내는 것보다 낫다).
    """

    project = "mock-project"

    def __init__(self) -> None:
        self._row_counts: dict[str, int] = {}

    def query(self, sql: str, job_config=None) -> _FakeQueryResult:
        digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        value = int(digest[:6], 16) % 100000 / 100.0  # 0.00 ~ 999.99
        sample_size = int(digest[6:9], 16) % 600 + 1  # 1 ~ 600
        return _FakeQueryResult({"value": value, "sample_size": sample_size})

    def load_table_from_dataframe(self, df, table_ref: str, job_config=None) -> _FakeLoadJob:
        self._row_counts[table_ref] = len(df)
        return _FakeLoadJob()

    def get_table(self, table_ref: str) -> _FakeTable:
        return _FakeTable(self._row_counts.get(table_ref, 0))


def install_mock() -> None:
    from pipeline import calculate

    fake_client = FakeBigQueryClient()
    calculate.get_bq_client = lambda: fake_client
    print("[dev_tools/fast_test_server] BigQuery 클라이언트를 가짜로 교체했습니다. 실제 수업에는 쓰지 마세요.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Claude 검증용 — BigQuery를 가짜로 바꾼 빠른 테스트 서버")
    parser.add_argument("--port", type=int, default=8517)
    args = parser.parse_args()

    install_mock()

    import streamlit.web.cli as stcli

    app_path = str(Path(__file__).resolve().parent.parent / "app.py")
    sys.argv = ["streamlit", "run", app_path, "--server.port", str(args.port), "--server.headless", "true"]
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()
