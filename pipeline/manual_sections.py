"""사람이 쓰는 장(2·5·6)을 관리하는 모듈.

pipeline/report.py가 만드는 마크다운에는 2·5·6장이 "> 이 장은 사람이
작성합니다." 자리표시자로 남는다(CLAUDE.md 1절: 원인 분석·개선 제안은
자동 작성하지 않는다). 이 모듈은 그 자리표시자를 사람이 실제로 쓴 글로
채우는 조립 담당이다 — 문장을 대신 짓지 않고, 이미 다른 곳(manual/sections.md)에
사람이 써 둔 것을 찾아 옮겨 붙일 뿐이다.

manual/sections.md 하나로 관리하는 이유: 리포트를 실행할 때마다 사람이 매번
새로 쓰게 하면 대상 기간이 바뀔 때마다 글이 사라진다. 파일 하나에 "이번 기간용
초안"을 미리 써 두고, 실행 시점에 그 내용을 끌어와 합친다 — 다만 그러면 "이 글이
지금 이 리포트 기간에 맞는 글인가"를 확인할 방법이 없어지므로, 프론트매터에
대상기간·작성일을 남겨 기간이 다르거나 오래됐으면 경고한다.
"""

from __future__ import annotations

import re
import sys
from datetime import date, datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
# [^\n]*\n?로 제목 텍스트까지("## 2. 배경·목적") 통째로 삼킨다 — \s 하나만
# 쓰면 "## 2. " 뒤의 "배경·목적" 제목 글자가 다음 장 내용의 앞부분으로
# 새어 들어간다(실제로 겪은 버그: load_manual이 "배경·목적\n\n\n\n이번..."을
# 돌려줌).
_CHAPTER_HEADING_RE = re.compile(r"(?m)^##\s+(\d+)\.[^\n]*\n?")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_PLACEHOLDER_RE = re.compile(r"> 이 장은 사람이 작성합니다\.\n(?:> .*(?:\n|$))*")

_STALE_DAYS = 60

_TEMPLATE_TITLES = {2: "배경·목적", 5: "원인 분석", 6: "개선 제안"}
_TEMPLATE_HINTS = {
    2: "이 리포트를 왜 만드는가, 누가 읽는가, 어떤 결정에 쓰이는가",
    5: '아래 "참고 — 위키에서 찾은 관련 분석"을 근거로 원인을 판정',
    6: "우선순위와 근거. 실행 가능성·비용을 함께",
}


# ── 공통 유틸 ────────────────────────────────────────────────────

def _strip_comments(text: str) -> str:
    """<!-- 힌트: ... --> 주석을 지운다. 힌트만 남고 실제 글이 없는 장을
    "내용 있음"으로 잘못 세지 않기 위해, 있는지 없는지를 판단하기 전에
    먼저 지운다.
    """
    return _COMMENT_RE.sub("", text)


def _to_date(value) -> date | None:
    """YAML은 "2026-08-20" 같은 값을 datetime.date로 자동 변환하지만, 따옴표로
    감쌌거나 형식이 다르면 문자열로 남는다 — 두 경우를 다 받는다. 파싱할 수
    없으면 None을 돌려주고, 그 이상 추측하지 않는다(오래됨 판정 자체를 생략).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except ValueError:
        return None


def _split_chapters(body: str) -> dict[int, str]:
    """본문을 "## N. 제목" 헤딩 기준으로 {장번호: 내용} dict로 쪼갠다.
    report.py의 헤딩 규칙과 정확히 같은 패턴(## 숫자.)을 써야, 두 모듈이
    "몇 장인가"를 다르게 셀 일이 없다.
    """
    headings = list(_CHAPTER_HEADING_RE.finditer(body))
    sections: dict[int, str] = {}
    for i, m in enumerate(headings):
        num = int(m.group(1))
        start = m.end()
        end = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        sections[num] = body[start:end]
    return sections


# ── 템플릿 ───────────────────────────────────────────────────────

def _render_template(period: str) -> str:
    lines = [
        "---",
        f"작성일: {datetime.now().strftime('%Y-%m-%d')}",
        f"대상기간: {period}",
        "작성자: (이름)",
        "---",
        "",
    ]
    for num in (2, 5, 6):
        lines.append(f"## {num}. {_TEMPLATE_TITLES[num]}")
        lines.append("")
        lines.append(f"<!-- 힌트: {_TEMPLATE_HINTS[num]} -->")
        lines.append("")
    return "\n".join(lines)


def _write_template(path: Path, period: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_render_template(period), encoding="utf-8")


# ── 함수 1: 읽기 ─────────────────────────────────────────────────

def load_manual(period: str) -> dict:
    """manual/sections.md를 읽어 {장번호: 내용} 형태의 dict로 돌려준다.

    파일이 없으면 이번 period로 템플릿을 새로 만들고 빈 dict를 돌려준다 —
    아직 아무도 안 쓴 상태이므로 "빈 dict"가 맞는 답이지, 힌트 텍스트를
    내용인 것처럼 돌려주면 merge_into_report가 자리표시자를 힌트 문구로
    바꿔버리는 잘못이 생긴다.

    프론트매터의 대상기간이 이번 요청 period와 다르면(예: 지난달 초안이
    아직 안 지워진 채 남아 있으면) "_경고" 목록에 남긴다 — 조용히 다른
    기간의 글을 이번 리포트에 섞어 넣지 않는다(CLAUDE.md 9절과 같은 원칙).
    작성일이 60일 이상 지났으면 같은 목록에 오래됨 경고도 남긴다. 두
    경고 다 리포트를 막지는 않는다 — 사람이 판단할 근거만 보태고, 진행
    여부는 사람이 정한다.
    """
    path = config.MANUAL_SECTIONS_PATH
    if not path.exists():
        _write_template(path, period)
        return {}

    text = path.read_text(encoding="utf-8")
    m = _FRONTMATTER_RE.match(text)
    if not m:
        # 프론트매터가 깨졌으면 추측해서 읽지 않는다 — 위키 스키마 노트 파싱과
        # 같은 원칙이다(CLAUDE.md 3절: 편집 표시를 파서가 해석하지 않는다).
        return {}

    raw_fm, body = m.group(1), m.group(2)
    try:
        fm = yaml.safe_load(raw_fm) or {}
    except yaml.YAMLError:
        return {}
    if not isinstance(fm, dict):
        return {}

    result: dict = {}
    for num, raw_content in _split_chapters(body).items():
        content = _strip_comments(raw_content).strip()
        if content:
            result[num] = content

    경고: list[str] = []
    대상기간 = fm.get("대상기간")
    if 대상기간 is not None and str(대상기간) != str(period):
        경고.append(f"이전 기간({대상기간}) 내용입니다")

    작성일_date = _to_date(fm.get("작성일"))
    if 작성일_date is not None:
        age_days = (datetime.now().date() - 작성일_date).days
        if age_days >= _STALE_DAYS:
            경고.append(f"작성일로부터 {age_days}일 지났습니다(오래됨)")

    result["_meta"] = {"작성일": fm.get("작성일"), "대상기간": 대상기간, "작성자": fm.get("작성자")}
    result["_경고"] = 경고
    return result


# ── 함수 2: 합치기 ───────────────────────────────────────────────

def merge_into_report(report_md: str, manual_dict: dict) -> tuple[str, list[int], list[int]]:
    """report_md의 사람 작성 자리표시자를 manual_dict의 내용으로 치환한다.

    반환 형태를 (문서, 치환된 장, 남은 장) 3개로 둔 이유: "치환된 장 목록과
    남은 장 목록을 함께 반환"하려면 문자열 하나만으로는 표현할 수 없다 —
    화면(6단계)에 "N개 장 병합됨, M개 장 비어 있음"을 보여주려면 호출자가
    그 목록을 그대로 받아야 한다.

    5장처럼 자리표시자 뒤에 자동 생성된 내용("### 참고 — 위키에서 찾은
    관련 분석")이 이어지는 장도 있다 — 그 부분은 절대 지우면 안 된다.
    그래서 장 전체를 통째로 바꾸지 않고, "> 이 장은 사람이 작성합니다."로
    시작하는 인용 블록만 정확히 찾아 그 부분만 사람 글로 바꾼다. manual_dict에
    해당 장 번호의 내용이 없으면 자리표시자를 그대로 둔다 — 없는 내용을
    빈 문자열로 지우면 "장이 통째로 사라졌다"와 "아직 안 썼다"를 구분할
    수 없게 된다.
    """
    headings = list(_CHAPTER_HEADING_RE.finditer(report_md))
    if not headings:
        return report_md, [], []

    replaced: list[int] = []
    remaining: list[int] = []
    pieces: list[str] = []
    cursor = 0

    for i, m in enumerate(headings):
        chapter_num = int(m.group(1))
        span_start = m.end()
        span_end = headings[i + 1].start() if i + 1 < len(headings) else len(report_md)

        pieces.append(report_md[cursor:span_start])
        chapter_text = report_md[span_start:span_end]

        content = manual_dict.get(chapter_num)
        if content:
            new_text, n = _PLACEHOLDER_RE.subn(content.strip() + "\n", chapter_text, count=1)
            if n > 0:
                chapter_text = new_text
                replaced.append(chapter_num)
            # 자리표시자가 없는 장(1·3·4·7·8 같은 자동 장)에 manual_dict가
            # 우연히 같은 번호를 갖고 있어도, 바꿀 자리가 없으니 그대로 둔다.
        elif _PLACEHOLDER_RE.search(chapter_text):
            remaining.append(chapter_num)

        pieces.append(chapter_text)
        cursor = span_end

    pieces.append(report_md[cursor:])
    return "".join(pieces), replaced, remaining


# ── 함수 3: 저장 ─────────────────────────────────────────────────

def save_manual(text: str, period: str) -> str:
    """편집 화면(예: app.py의 text_area)에서 고친 sections.md 전체 텍스트를
    저장한다. 저장 직전에 프론트매터의 "작성일"·"대상기간"을 지금 값으로
    강제로 맞춘다.

    강제로 맞추는 이유: 사람이 그 두 필드를 깜빡 잊고 안 고쳐도(또는 일부러
    안 건드려도), 방금 저장한 편집은 "지금 막 확정한 글"이지 지난 초안이
    아니다. load_manual의 "이전 기간"·"오래됨" 경고가 저장 직후에도 뜨면,
    방금 쓴 걸 방금 또 오래된 것처럼 표시하는 모순이 생긴다.

    프론트매터를 통째로 다시 만들지 않고 정규식으로 두 줄만 바꾸는 이유:
    yaml.safe_dump로 다시 쓰면 키 순서·따옴표 스타일이 바뀌어 사람이 원래
    써둔 형태와 달라진다 — 나머지(작성자 등)는 사람이 쓴 그대로 남겨야
    한다.
    """
    today = datetime.now().strftime("%Y-%m-%d")
    m = _FRONTMATTER_RE.match(text)

    if not m:
        # 프론트매터를 사람이 통째로 지웠으면, 추측해서 되살리지 않고
        # 새 프론트매터를 하나 만들어 앞에 붙인다 — 본문(사람이 쓴 글)은
        # 그대로 보존한다.
        new_text = f"---\n작성일: {today}\n대상기간: {period}\n작성자: (이름)\n---\n\n{text}"
    else:
        raw_fm, body = m.group(1), m.group(2)

        raw_fm, n = re.subn(r"(?m)^작성일\s*:.*$", f"작성일: {today}", raw_fm, count=1)
        if n == 0:
            raw_fm = f"작성일: {today}\n" + raw_fm

        raw_fm, n = re.subn(r"(?m)^대상기간\s*:.*$", f"대상기간: {period}", raw_fm, count=1)
        if n == 0:
            raw_fm = f"대상기간: {period}\n" + raw_fm

        new_text = f"---\n{raw_fm}\n---\n{body}"

    path = config.MANUAL_SECTIONS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new_text, encoding="utf-8")
    return new_text
