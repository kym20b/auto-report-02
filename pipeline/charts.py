"""4단계 — 대시보드 추이 차트를 위한 데이터 준비.

CLAUDE.md 9절: 유효구간 밖·표본부족을 0이나 빈 값으로 조용히 처리하지 않는다.
추이 차트에서 이 원칙을 어기면 특히 위험하다 — 유효구간 밖인 달을 0으로 그리면
실제로는 "판단 근거가 없는 구간"인데 그래프에서는 "급락"으로 보인다. 그래서 이
모듈은 값이 없는 달을 None으로 그대로 둔다. None을 선 끊김으로 그릴지, 다른
방식으로 표시할지는 차트를 실제로 그리는 쪽(app.py)의 책임이다 — 이 모듈은
데이터만 준비한다.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable

import pandas as pd
from google.cloud import bigquery

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from pipeline import calculate  # noqa: E402

_TREND_COLUMNS = ["metric_id", "month", "value", "status"]


def _load_metrics_catalog() -> dict:
    return json.loads(config.METRICS_CATALOG_PATH.read_text(encoding="utf-8"))


def build_trend(
    metric_ids: list[str],
    end_period: str,
    months: int,
    staging_map: dict,
    client: bigquery.Client,
    override: bool = False,
    progress_callback: Callable[[int, int], None] | None = None,
) -> pd.DataFrame:
    """metric_ids를 end_period부터 거꾸로 months개월치 추이로 계산한다(long format).

    당월(end_period)에만 staging_map을 적용한다. 스테이징 테이블은 이번 업로드
    하나로 WRITE_TRUNCATE되어 그 달의 행만 담고 있으므로, 그보다 이전 달을
    스테이징에서 조회하면 결과가 조용히 비어버린다(calculate.py의
    _effective_staging_map과 같은 이유) — 그래서 당월이 아닌 달은 항상 원본
    테이블({})로 조회한다.

    override는 과거 달에는 절대 적용하지 않는다 — 이번 실행에서 유효구간
    확장을 승인했다고 해서 그 승인이 다른(과거) 달의 값까지 소급 적용되면
    안 되기 때문이다. 하지만 당월(end_period)은 다르다: 2단계 게이트에서
    사용자가 이미 "이번 실행"의 유효구간 확장을 승인했다면, 그 승인은 정확히
    이 (지표, 당월) 조합에 대한 것이므로 여기서도 그대로 재사용해야 한다.
    그렇지 않으면 대시보드 카드에는 당월 값이 뜨는데 추이 차트에는 당월
    지점이 통째로 비어버리는 모순이 생긴다 — 이 함수의 override 인자는 그
    호출자(2단계 게이트의 승인 결과)가 그대로 전달하는 값이다.

    과거 달이든 당월이든, 승인 없이 유효구간 밖이면 status="유효구간 밖",
    value=None으로 남는다. 이걸 0으로 채우면 그래프가 실제로 없는 급락처럼
    보이므로, 호출하는 쪽(차트 렌더링)이 반드시 선 끊김(결측)으로 그려야
    한다 — 이 함수는 그 판단에 필요한 None을 그대로 보존해서 넘겨줄 뿐,
    대신 채워 넣지 않는다.

    (metric_id, month) 계산 결과를 build_trend 실행 전체에서 캐시로 공유한다.
    예를 들어 mrr_growth_rate(시차 -1)가 필요로 하는 mrr@전월 값은, 그 전월
    자체를 이 함수가 별도로 순회하며 계산할 때도 필요하다 — 달마다 독립된 새
    cache로 calculate.calculate()를 부르면 같은 (metric_id, month)를 두 번
    쿼리하게 된다. calculate.calculate()의 cache 인자에 하나의 dict를 계속
    넘겨서 이 중복을 없앤다.

    progress_callback(done, total)을 넘기면 달을 하나 계산할 때마다 호출한다 —
    Streamlit 진행바(st.progress)에 연결하기 위한 훅이며, 넘기지 않으면 아무
    일도 하지 않는다.
    """
    metrics_catalog = _load_metrics_catalog()
    metrics_to_run = [m for k, m in metrics_catalog.items() if k != "_meta"]

    start_period = calculate.shift_month(end_period, -(months - 1))
    month_list = calculate.month_range(start_period, end_period)

    shared_cache: dict[tuple[str, str], dict] = {}
    frames: list[pd.DataFrame] = []

    for i, month in enumerate(month_list):
        is_current = month == end_period
        eff_staging_map = staging_map if is_current else {}
        eff_override = override if is_current else False
        month_df = calculate.calculate(
            metrics_to_run,
            (month, month),
            eff_staging_map,
            client,
            override=eff_override,
            cache=shared_cache,
        )
        frames.append(month_df[month_df["metric_id"].isin(metric_ids)])

        if progress_callback is not None:
            progress_callback(i + 1, len(month_list))

    if not frames:
        return pd.DataFrame(columns=_TREND_COLUMNS)

    result = pd.concat(frames, ignore_index=True)
    return result[_TREND_COLUMNS]
