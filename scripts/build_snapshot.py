"""배포용 읽기 전용 데모 스냅샷을 만든다.

Streamlit Cloud에 배포하는 demo_app.py는 BigQuery에 연결하지 않는다 —
서비스 계정 키를 배포 환경에 두지 않기 위해서다(README.md "배포" 절). 대신
이 스크립트가 로컬(BigQuery 접근 가능한 환경)에서 run_pipeline.py로 실제
파이프라인을 한 번 돌려 그 결과를 demo_snapshot/에 고정 파일명으로 복사해
둔다 — demo_app.py는 이 폴더만 읽는다.

git push 전에 .githooks/pre-push가 이 스크립트를 자동으로 돌린다
(`git config core.hooksPath .githooks`로 활성화). 스냅샷이 실제로 바뀌었으면
push를 막고 사람이 직접 git add demo_snapshot/ && git commit 하도록 안내한다
— 훅이 대신 커밋하지 않는다(변경 사항을 조용히 커밋하지 않는다는 원칙과 같다).
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import run_pipeline  # noqa: E402

DEMO_CSV = _PROJECT_ROOT / "demo_data" / "usage_history_2025-01.csv"
SCRATCH_DIR = _PROJECT_ROOT / ".snapshot_tmp"
SNAPSHOT_DIR = _PROJECT_ROOT / "demo_snapshot"

# demo_app.py가 읽는 파일 목록과 정확히 맞춘다 — 여기서 하나를 빼거나 이름을
#바꾸면 demo_app.py도 함께 고쳐야 한다.
_FILES_TO_COPY = [
    "metrics.csv",
    "comparison.csv",
    "validation.json",
    "report.md",
    "report.pdf",
    "email_draft.html",
    "email_draft.txt",
    "email_draft.json",
    "run_log.json",
]


def main() -> int:
    if not DEMO_CSV.exists():
        print(f"오류: 데모 입력 파일이 없습니다 — {DEMO_CSV}")
        return 2

    if SCRATCH_DIR.exists():
        shutil.rmtree(SCRATCH_DIR)
    SCRATCH_DIR.mkdir(parents=True)

    exit_code = run_pipeline.main(
        ["--file", str(DEMO_CSV), "--approve-extension", "--output-dir", str(SCRATCH_DIR)]
    )
    if exit_code != 0:
        print(f"오류: run_pipeline.py 실행 실패(exit {exit_code}) — 스냅샷을 갱신하지 않습니다.")
        shutil.rmtree(SCRATCH_DIR, ignore_errors=True)
        return exit_code

    run_dirs = sorted(SCRATCH_DIR.glob("run_*"))
    if not run_dirs:
        print("오류: run_pipeline.py가 run 폴더를 만들지 않았습니다.")
        shutil.rmtree(SCRATCH_DIR, ignore_errors=True)
        return 2
    run_dir = run_dirs[-1]

    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    copied, missing = [], []
    for filename in _FILES_TO_COPY:
        src = run_dir / filename
        if src.exists():
            shutil.copy2(src, SNAPSHOT_DIR / filename)
            copied.append(filename)
        else:
            missing.append(filename)

    shutil.rmtree(SCRATCH_DIR, ignore_errors=True)

    print(f"스냅샷 갱신 완료 — {SNAPSHOT_DIR}")
    print(f"  복사됨: {', '.join(copied)}")
    if missing:
        print(f"  없음(생략): {', '.join(missing)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
