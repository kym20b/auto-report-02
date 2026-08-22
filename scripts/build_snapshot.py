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

import json
import shutil
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))

import run_pipeline  # noqa: E402

DEMO_CSV = _PROJECT_ROOT / "demo_data" / "usage_history_2025-01.csv"
SCRATCH_DIR = _PROJECT_ROOT / ".snapshot_tmp"
SNAPSHOT_DIR = _PROJECT_ROOT / "demo_snapshot"

# 데모 CSV의 대상 기간에 맞춘 고정값 — run_pipeline.py --as-of로 넘긴다.
# 이걸 고정하지 않으면 확정_시각·생성일시가 실행마다 달라져서, 입력이 완전히
# 같아도 report.md·report.pdf가 매번 다른 바이트가 된다. 그러면 .githooks/
# pre-push의 git diff가 "진짜 변경"과 "그냥 다시 돌려서 생긴 시각 차이"를
# 구분하지 못해 매번 push를 막아버린다(실제로 겪은 문제).
FIXED_AS_OF = "2025-01-01T00:00:00"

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
        [
            "--file", str(DEMO_CSV),
            "--approve-extension",
            "--output-dir", str(SCRATCH_DIR),
            "--as-of", FIXED_AS_OF,
        ]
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

    # email_draft.json의 첨부 "path"는 .snapshot_tmp/run_YYYYMMDD_HHMM/처럼
    # 실행마다 달라지는 스크래치 경로를 담고 있다 — 그대로 두면 metrics.csv
    # 등 실제 내용이 하나도 안 바뀌었어도 이 파일만으로 git diff가 매번
    # 발생한다. 스냅샷 안에서의 상대 경로로 정규화해 재현 가능하게 만든다.
    email_meta_path = SNAPSHOT_DIR / "email_draft.json"
    if email_meta_path.exists():
        meta = json.loads(email_meta_path.read_text(encoding="utf-8"))
        for attachment in meta.get("attachments", []):
            attachment["path"] = f"demo_snapshot/{attachment['filename']}"
        email_meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"스냅샷 갱신 완료 — {SNAPSHOT_DIR}")
    print(f"  복사됨: {', '.join(copied)}")
    if missing:
        print(f"  없음(생략): {', '.join(missing)}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
