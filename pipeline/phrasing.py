"""숫자를 문장으로 바꾸는 규칙 모듈.

pipeline/report.py(6단계)가 만드는 문장은 "사실과 변동만 서술"해야 한다
(CLAUDE.md 6절: 기계적 검증만 했다고 리포트에 명시하는 것과 같은 이유 —
근거가 약한 문장이 강한 확신처럼 읽히면 안 된다). 이 모듈은 그 규칙을
코드로 못 박는다 — 문장을 조립하는 쪽(report.py)이 매번 "이 표현을 써도
되나"를 새로 판단하지 않도록, 여기서 만든 문장은 이미 안전하다는 게 계약이다.

이 모듈은 pipeline/calculate.py·compare.py의 DataFrame 행(dict 또는
pandas.Series, `.get()`으로 접근)을 그대로 받는다. common.py의 표시
포맷터(format_money 등)와 겹치는 부분이 있지만 의도적으로 분리했다 —
common.py는 metrics_catalog까지 봐야 판단할 수 있는 "화면 표시"용이고,
이 모듈은 지표명 문자열 하나로 판단하는 "문장 생성"용이라 입력 모양 자체가
다르다(entry+metrics_catalog가 아니라 value+유형+지표명).
"""

from __future__ import annotations

import re

import pandas as pd


def _is_missing(value) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _has_batchim(word: str) -> bool:
    """단어 끝 글자에 받침이 있는지 본다. 완성형 한글 음절이 아니면(영문 약어
    등) 받침이 없는 것으로 본다 — 지표명이 "arpu"처럼 한글이 아닐 수 있어서,
    판정 못 하는 경우까지 무리해서 맞히지 않고 보수적으로 하나를 고정한다.
    """
    if not word:
        return False
    code = ord(word[-1])
    if 0xAC00 <= code <= 0xD7A3:
        return (code - 0xAC00) % 28 != 0
    return False


def _topic_josa(word: str) -> str:
    """"은/는" 중 맞는 조사를 고른다. 지표명이 사람이 위키에서 자유롭게 짓는
    문자열이라("사용 기준 활성 사용자 수"처럼 받침 없이 끝나는 이름도 흔함)
    "은"으로 고정하면 문법이 자주 틀린다 — 문장이 안전하려면 뜻뿐 아니라
    문법도 맞아야 사람이 그대로 리포트에 옮겨 쓸 수 있다.
    """
    return "은" if _has_batchim(word) else "는"


# ── 함수 1: 값 서식 ────────────────────────────────────────────────

def fmt_value(value, 유형: str | None, 지표명: str | None) -> str:
    """값 하나를 문장에 바로 넣을 수 있는 문자열로 바꾼다.

    "GB" 판정을 지표명 문자열로 하는 이유: avg_data_usage 같은 지표는
    metrics_catalog 유형이 "수량형"이라 유형만으로는 원/%/GB 중 뭔지
    구분되지 않는다. 위키 정의서의 "단위" 프론트매터를 참조하는 게 더
    정확하지만, 이 함수는 그 카탈로그를 받지 않기로 한 설계라(모듈
    docstring 참고) 지표명 문자열로 대신 판별한다 — 그래서 이 판정은
    지표명이 정확히 "데이터 사용량"을 포함할 때만 맞는다는 한계가 있다.

    "율"/"률"로 끝나는지를 GB 판정보다 먼저 보는 이유: usage_decline_rate_3m
    ("3개월 데이터 사용량 감소율")처럼 지표명에 "데이터 사용량"이 들어
    있어도 실제로는 비율(값이 -0.09 같은 분수)인 지표가 있다 — GB 판정을
    먼저 적용하면 "-0.1 GB"처럼 뜻이 통하지 않는 값이 나온다. 이 카탈로그는
    비율형 지표 이름을 전부 "~율"/"~률"로 짓는 관례를 따르므로(재문의율·
    이탈률·감소율·성장률·등록률 등), 이 접미사를 GB보다 먼저 확인하면 실제로
    발생한 이 충돌을 막을 수 있다.

    카운트형의 단위(명/건)도 같은 이유로 지표명에서 찾는다. 둘 다 없으면
    단위를 지어내지 않고 숫자만 콤마로 끊어 보여준다 — 모르는 단위를
    추측해서 붙이면 CLAUDE.md 9절이 금지하는 "조용한 추측"이 된다.

    **알려진 한계**: 파생형 지표(유형 문자열이 "파생형")는 분자·분모의 실제
    유형을 알아야 원/%인지 판별되는데(예: arpu = 금액 ÷ 명 = 원), 이 함수는
    metrics_catalog를 받지 않아 그 구조를 못 본다. "매출/금액/비용/손실/수익"
    같은 돈 낱말과 "율/률" 접미사로 흔한 경우는 지표명에서 대신 잡지만, 이
    낱말에 안 걸리는 파생형(예: 금액도 비율도 아닌 새 조합)은 여전히 단위
    없이 숫자만 나온다. 정확히 하려면 common.py의 display_kind처럼
    metrics_catalog까지 봐야 한다.
    """
    if value is None or _is_missing(value):
        return "값 없음"

    지표명 = 지표명 or ""

    if 지표명.endswith("율") or 지표명.endswith("률"):
        return f"{value * 100:.1f}%"

    if "데이터 사용량" in 지표명:
        return f"{value:,.1f} GB"

    if 유형 == "금액형" or (유형 and "금액" in 유형):
        return f"{value:,.0f}원"

    if 유형 == "비율형" or (유형 and "비율" in 유형):
        return f"{value * 100:.1f}%"

    if 유형 == "카운트형" or (유형 and "카운트" in 유형):
        if "고객" in 지표명:
            unit = "명"
        elif "건" in 지표명:
            unit = "건"
        else:
            unit = ""
        return f"{value:,.0f}{unit}"

    # 파생형(예: arpu = billed_revenue_active ÷ active_customers_contract)은
    # 유형 문자열이 "파생형"이라 위 어떤 분기에도 안 걸린다. 분자·분모의 실제
    # 유형을 추적하려면 metrics_catalog가 있어야 하는데(common.display_kind가
    # 하는 일) 이 함수는 그걸 받지 않기로 했으므로, "데이터 사용량"·"율/률"과
    # 같은 방식으로 지표명에서 돈 관련 낱말을 찾아 대신 판별한다.
    if any(kw in 지표명 for kw in ("매출", "금액", "비용", "손실", "수익")):
        return f"{value:,.0f}원"

    return f"{value:,.2f}"


# ── 함수 2: 변화 서식 ───────────────────────────────────────────────

def fmt_change(row) -> str:
    """전월 대비 변화를 절대값+상대율(비율 지표는 %p까지) 한 덩어리로 만든다.

    "0이면 변화 없음"을 별도로 처리하는 이유: 절대변화가 정확히 0인데
    "+0원 (+0.00%)"처럼 부호를 붙이면 마치 아주 작은 증가가 있었던 것처럼
    읽힌다. 변화가 없다는 사실 자체를 문장으로 명시하는 편이 더 정확하다.

    전월 값이 없을 때(신규 유효구간 등) 0이나 빈칸으로 채우지 않고
    "비교 불가"라고 쓰는 이유는 CLAUDE.md 9절과 같다 — 판단 근거가 없는
    상태를 있는 것처럼 보이게 하지 않는다.
    """
    전월 = row.get("전월")
    if _is_missing(전월):
        return "전월 자료 없음 — 비교 불가"

    절대변화 = row.get("절대변화")
    if _is_missing(절대변화):
        return "전월 자료 없음 — 비교 불가"

    if 절대변화 == 0:
        return "변화 없음 (0.00%)"

    유형 = row.get("유형")
    지표명 = row.get("지표명")
    상대변화율 = row.get("상대변화율")
    퍼센트포인트변화 = row.get("퍼센트포인트변화")

    # 퍼센트포인트변화가 채워져 있는 지표만 %p를 함께 쓴다 — 이 행 자체에서
    # 판단 가능한 유일한 신호라서다(파생형 비율 지표는 metrics_catalog을
    # 봐야 비율인지 알 수 있는데, 이 함수는 row만 받으므로 그 판별을
    # 흉내 내지 않는다. pipeline/compare.py의 같은 한계를 그대로 물려받음).
    if not _is_missing(퍼센트포인트변화):
        rate_text = f"{상대변화율:+.2f}%" if not _is_missing(상대변화율) else "산출 불가"
        return f"{퍼센트포인트변화:+.1f}%p ({rate_text})"

    부호 = "+" if 절대변화 >= 0 else "-"
    값_text = fmt_value(abs(절대변화), 유형, 지표명)
    rate_text = f"{상대변화율:+.2f}%" if not _is_missing(상대변화율) else "산출 불가"
    return f"{부호}{값_text} ({rate_text})"


# ── 함수 3: 지표 한 문장 ─────────────────────────────────────────────

def describe_metric(row, status: str) -> str:
    """지표 값을 근거 강도에 맞는 한 문장으로 만든다.

    status별로 문장을 다르게 쓰는 이유: "OK"와 "표본부족"이 같은 문장
    형태로 나오면, 표본이 부족해 근거로 못 쓰는 값도 확정된 사실처럼
    읽힌다(CLAUDE.md 6절: 표본 부족은 "값은 내되 결론 근거로 쓰지 않음을
    명시"). "구간확장"도 마찬가지로, 위키 정의서가 보증하지 않는 기간의
    값이라는 사실을 문장에서 매번 다시 밝힌다 — 승인은 이번 실행 한정이지
    영구 적용이 아니다.
    """
    지표명 = row.get("지표명") or "지표"
    유형 = row.get("유형")
    값 = fmt_value(row.get("value"), 유형, 지표명)
    은는 = _topic_josa(지표명)

    if status == "OK":
        sentence = f"{지표명}{은는} {값}이다."
    elif status == "구간확장":
        sentence = f"{지표명}{은는} {값}이다(정의서 유효구간 밖, 확장 승인)."
    elif status == "표본부족":
        n = row.get("sample_size")
        n_text = f"{n:,.0f}" if not _is_missing(n) else "확인 불가"
        sentence = f"{지표명}{은는} {값}으로 나타나나 표본 {n_text}건으로 기준 미달이어서 근거로 쓰지 않는다."
    elif status == "유효구간 밖":
        sentence = f"{지표명}{은는} 정의서 유효구간 밖이라 계산되지 않았다."
    elif status == "계산오류":
        sentence = f"{지표명}{은는} 계산 중 오류가 발생해 값이 없다."
    else:
        sentence = f"{지표명}{은는} {값}이다."

    if row.get("임계값_상태") == "잠정":
        sentence += " (임계값 잠정)"

    return sentence


# ── 함수 4: 변화 한 문장 ─────────────────────────────────────────────

def describe_change(row, threshold: float) -> str:
    """전월 대비 변화가 임계값을 넘었는지만 사실로 말한다.

    "초과했다/이내다"만 쓰고 "증가해서 좋다/줄어서 나쁘다" 같은 방향성
    판단을 넣지 않는 이유: 변화의 좋고 나쁨은 지표 성격에 따라 반대가
    되기도 한다(예: 매출 증가는 보통 긍정적이지만 이탈률 증가는 그
    반대다). 이 함수는 어느 지표인지 모른 채로도 안전한 문장만 만든다 —
    방향에 대한 해석은 5장(원인 분석, 사람이 쓰는 장)의 몫이다.
    """
    지표명 = row.get("지표명") or "지표"
    변화_text = fmt_change(row)
    상대변화율 = row.get("상대변화율")
    은는 = _topic_josa(지표명)

    if _is_missing(상대변화율):
        return f"{지표명}{은는} {변화_text}."

    if abs(상대변화율) >= threshold:
        return f"{지표명}{은는} 전월 대비 {변화_text}로 임계값 {threshold:g}%를 초과했다."
    return f"{지표명}{은는} 전월 대비 {변화_text}로 임계값 이내다."


# ── 함수 5: 금지 표현 검사 ────────────────────────────────────────────

_FORBIDDEN_TERMS: dict[str, list[str]] = {
    "인과": ["때문", "탓", "원인은"],
    "제안": ["해야", "필요하다", "권장", "제안"],
    "가치판단": ["개선", "악화", "우려", "심각", "양호", "positive", "negative"],
}

# "따라서 ~ 이다"는 낱말 하나가 아니라 문형이라 목록에 넣을 수 없다 — "따라서"로
# 시작해 문장 안에서 "이다"로 끝맺는 인과적 결론 패턴을 정규식으로 따로 잡는다.
_CAUSAL_CONCLUSION_RE = re.compile(r"따라서[^.!?\n]{0,40}이다")


def check_forbidden(text: str) -> list[str]:
    """금지 표현이 섞여 있으면 "분류: 표현" 형태로 전부 돌려준다(없으면 빈 목록).

    하나라도 있으면 검사를 멈추지 않고 전부 모아서 돌려주는 이유: 리포트
    작성자가 한 번에 하나씩 고치며 여러 번 이 함수를 다시 돌리게 하지
    않기 위해서다. 리포트 생성 직후 이 함수로 자체 검사하고, 반환값이
    비어 있지 않으면 호출자가 경고를 출력해야 한다 — 이 함수 자체는
    텍스트를 고치거나 예외를 던지지 않는다(판정만 하고 수정은 안 한다는
    원칙은 CLAUDE.md 2절의 승인 게이트 원칙과 같다).
    """
    if not text:
        return []

    lowered = text.lower()
    found: list[str] = []
    for category, terms in _FORBIDDEN_TERMS.items():
        for term in terms:
            if term.lower() in lowered:
                found.append(f"{category}: '{term}'")

    if _CAUSAL_CONCLUSION_RE.search(text):
        found.append("인과: '따라서 ~ 이다'")

    return found
