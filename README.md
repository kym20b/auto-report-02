# auto-report — 월간 리포트 자동화 도구

데이터 파일 하나를 넣으면 지표 계산부터 이메일 초안까지 자동으로 흐르고, 사람은 세 번만 승인하는 파이프라인입니다. 설계 결정과 8단계 흐름의 전체 배경은 [CLAUDE.md](./CLAUDE.md)에, 화면·PDF 디자인 원칙은 [DESIGN.md](./DESIGN.md)에 있습니다 — 코드를 고치기 전에 먼저 읽으세요.

## 빠른 시작

```bash
pip install -r requirements.txt

# 1) 위키에서 카탈로그 export (지표 정의·스키마가 바뀔 때마다 다시 실행)
python catalog/export_catalog.py

# 2-a) 화면으로 실행
streamlit run app.py

# 2-b) 또는 CLI로 1~7단계까지 한 번에 (8단계 발송 확정은 화면에서)
python run_pipeline.py --file 데이터파일.csv --approve-extension
```

BigQuery 접근 권한이 필요합니다(`gcloud auth application-default login`). `config.py`의 `BQ_PROJECT`·`BQ_DATASET`을 프로젝트에 맞게 지정하세요.

## 재현성 확인

같은 파일을 넣었을 때 항상 같은 결과가 나오는지는 아래로 확인합니다.

```bash
python -m pytest tests/ -v
# 또는
python tests/test_reproducible.py
```

## 진행 현황 점검

이 프로젝트를 6주차 교안을 따라 만들고 있다면, 프로젝트 폴더 안에서 `/progress`(Claude Code 슬래시 커맨드, `.claude/commands/progress.md`)로 Day1~4 산출물이 갖춰졌는지 구조만 빠르게 점검할 수 있습니다.

## 본인 프로젝트로 이식하기

이 앱은 `customer-churn-dashboard`와 완전히 독립된 폴더입니다(CLAUDE.md 5-4절) — 코드를 그대로 복사해 다른 도메인(마케팅·CS·운영 등)에 이식할 수 있도록 설계했습니다. 이식할 때 고치는 곳은 항상 다음 세 곳뿐입니다.

1. **위키(`06_metrics/`·`02_data/`)** — 지표 정의·테이블 스키마를 본인 업무에 맞게 새로 씁니다. 앱 코드에는 지표 정의를 절대 쓰지 않습니다(CLAUDE.md 9절).
2. **`catalog/export_catalog.py` 실행** — 위키를 고친 뒤 다시 돌려 `catalog/*.json`을 갱신합니다. 앱은 이 스냅샷만 읽습니다.
3. **`config.py`** — `BQ_PROJECT`·`BQ_DATASET`·`EMAIL_TO`·`EMAIL_FROM`·`MOM_THRESHOLD` 등 실행 설정값만 바꿉니다.

`pipeline/*.py`·`app.py`의 코드 자체는 건드릴 필요가 없습니다 — 계산 로직이 지표별 하드코딩 SQL이 아니라 카탈로그의 계산 명세(원천·집계·조인·조건)로 SQL을 조립하는 구조이기 때문입니다(CLAUDE.md 5-2절). 코드를 고쳐야 답이 나온다면, 대개 위키 정의서가 아직 그 지표의 계산 구조를 다 담지 못한 것입니다.

## 배포 — Streamlit Cloud (읽기 전용 데모)

`app.py`는 BigQuery에 실시간으로 연결하므로, Streamlit Cloud 같은 공개 배포 환경에 그대로 올리려면 서비스 계정 키를 배포 환경에 두어야 합니다. 이 프로젝트는 그 대신 **키를 배포 환경에 전혀 두지 않는 스냅샷 방식**을 씁니다.

- `app.py` — 로컬 전용. 파일 업로드부터 발송 확정까지 8단계 전체가 살아있는 진짜 작업 도구입니다. BigQuery 접근 권한이 있는 환경에서만 씁니다.
- `demo_app.py` — 배포용. `demo_snapshot/`에 미리 저장해 둔 결과만 읽어서 보여주는 읽기 전용 페이지입니다. BigQuery에 전혀 연결하지 않으므로 서비스 계정 키가 필요 없습니다.

### 스냅샷 만들기 (로컬에서, BigQuery 접근 가능한 환경)

```bash
python scripts/build_snapshot.py
```

`demo_data/`의 고정 샘플 파일로 파이프라인을 실제로 한 번 돌려, 그 결과(`report.md`·`report.pdf`·`metrics.csv`·`email_draft.*` 등)를 `demo_snapshot/`에 고정 파일명으로 복사합니다. `demo_snapshot/`은 `.gitignore` 대상이 아니라 **커밋해서 GitHub에 올리는 폴더**입니다 — Streamlit Cloud는 이 파일들을 리포지토리에서 그대로 읽습니다.

### git push마다 스냅샷을 최신으로 유지하기

한 번만 활성화합니다.

```bash
git config core.hooksPath .githooks
```

이후 `git push`할 때마다 `.githooks/pre-push`가 자동으로 `scripts/build_snapshot.py`를 돌려 스냅샷을 다시 만듭니다. 커밋된 내용과 달라졌으면 push를 그 자리에서 막고 안내를 출력합니다 — 훅이 대신 커밋하지 않습니다.

```
git add demo_snapshot/ && git commit -m "chore: 데모 스냅샷 갱신"
```

으로 직접 커밋한 뒤 다시 push하면 됩니다. **최초 1회는 `demo_snapshot/`이 아직 한 번도 커밋되지 않았다는 별도 안내와 함께 push가 막힙니다** — 위 명령으로 처음 커밋해야 그 다음부터 훅이 "달라졌는지" 비교할 기준이 생깁니다.

### Streamlit Cloud에 연결하기

앱 생성 시 **Main file path를 `demo_app.py`로 지정**합니다(`app.py`가 아닙니다). Secrets 설정은 필요 없습니다 — BigQuery 클라이언트를 아예 만들지 않기 때문입니다.

## 폴더 구조

전체 폴더 구조와 각 모듈의 역할은 [CLAUDE.md 8절](./CLAUDE.md#8-폴더-구조)을 참고하세요.

## 8주차 예정

- `pipeline/send.py` — 실제 SMTP 발송 로직을 채웁니다. 지금은 자리만 잡혀 있습니다.
- 8단계("발송 확정")는 지금은 `outputs/run_*/`에 `APPROVED` 마커를 남기는 것으로 끝납니다.
