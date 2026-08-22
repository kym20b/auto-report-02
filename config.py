"""프로젝트 설정. CLAUDE.md 8절 폴더 구조와 짝을 이룬다.

지표·스키마 정의는 여기 두지 않는다 (CLAUDE.md 9절 금지 항목).
이 파일에는 경로·프로젝트ID·데이터셋명·수신자 예시값 같은 실행 설정만 둔다.
"""

from pathlib import Path

# ── 위키 경로 ──────────────────────────────────────────────
# 이 폴더의 형제 폴더 중 06_metrics 폴더를 가진 첫 번째 폴더를 위키로 자동 인식한다.
# 자동 탐지가 실패하거나(형제 폴더가 여러 개거나 이름이 바뀐 경우) 위키가
# 다른 위치에 있다면, 아래 줄의 주석을 풀고 경로를 직접 지정하라:
#
#     WIKI_PATH = Path(r"C:\path\to\my-wiki-02")
#
WIKI_PATH: Path | None = None

_PROJECT_ROOT = Path(__file__).resolve().parent


def _find_wiki_path() -> Path | None:
    parent = _PROJECT_ROOT.parent
    if not parent.is_dir():
        return None
    for sibling in sorted(parent.iterdir()):
        if sibling.is_dir() and (sibling / "06_metrics").is_dir():
            return sibling.resolve()
    return None


if WIKI_PATH is None:
    WIKI_PATH = _find_wiki_path()

if WIKI_PATH is None:
    import warnings

    warnings.warn(
        "위키 경로를 찾지 못했습니다. config.py의 WIKI_PATH를 직접 지정하세요.",
        stacklevel=2,
    )


# ── BigQuery ──────────────────────────────────────────────
BQ_PROJECT: str | None = None  # None이면 ADC(Application Default Credentials) 기본 프로젝트 사용
BQ_DATASET = "project1_day1"
STAGING_PREFIX = "staging_"

# ── 이메일 (예시값 — 실제 주소를 코드에 쓰지 않는다, CLAUDE.md 5-3절) ──
EMAIL_TO = ["example-recipient@example.com"]
EMAIL_FROM = "example-sender@example.com"
EMAIL_SUBJECT_PREFIX = "[월간 리포트]"

# ── 검증 ──────────────────────────────────────────────────
MIN_SCHEMA_MATCH = 0.8  # 업로드 파일과 카탈로그 스키마의 최소 일치율
MOM_THRESHOLD = 5.0  # 전월 대비 상대변화율(%) 이상 변동 경고 임계값

# ── 추이 ──────────────────────────────────────────────────
TREND_MONTHS = 6  # 대시보드 추이 차트의 기본 개월 수

# ── 폴더 경로 (절대경로화) ────────────────────────────────
CATALOG_DIR = (_PROJECT_ROOT / "catalog").resolve()
PIPELINE_DIR = (_PROJECT_ROOT / "pipeline").resolve()
OUTPUTS_DIR = (_PROJECT_ROOT / "outputs").resolve()
FONTS_DIR = (_PROJECT_ROOT / "fonts").resolve()
MANUAL_DIR = (_PROJECT_ROOT / "manual").resolve()

METRICS_CATALOG_PATH = CATALOG_DIR / "metrics_catalog.json"
SCHEMA_CATALOG_PATH = CATALOG_DIR / "schema_catalog.json"
INSIGHTS_CATALOG_PATH = CATALOG_DIR / "insights_catalog.json"
MANUAL_SECTIONS_PATH = MANUAL_DIR / "sections.md"
