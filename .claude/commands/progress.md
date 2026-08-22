---
description: 6주차 교안(Day1~4) 기준으로 auto-report-02의 완료 현황을 구조로 점검하고, 남은 작업을 즉시 진행 가능한 목록으로 정리합니다
argument-hint: (생략 시 전체) | day1 | day2 | day3 | day4
---

# auto-report-02 진행 현황 점검

인자로 받은 대상: **$ARGUMENTS** (비어 있으면 Day1~4 전체)

아래 절차대로 점검하고, 마지막에 결과표 + "다음 진행 가능 작업" 목록을 출력한다.

---

## 0. 이 점검의 성격 (반드시 지킬 것)

**이 명령은 "구조"만 본다. "내용의 질"은 판단하지 않는다.** 파일·함수·폴더가 존재하는지만 보고, 그 코드가 잘 짜였는지는 보지 않는다.

**Day5_교안.md는 이 점검 대상이 아니다. 절대 읽거나 참고하지 않는다** — Day5는 실습이 아니라 별도 프로젝트 성격이라, 6주차 "교안 진도"의 완료 기준에서 제외한다. Day1~4만 본다.

아래 표는 6주차 교안(`../교안/6주차 교안/Day1~4_교안.md`)의 "오늘의 산출물" 절에서 그대로 옮긴 것이다. 교안 자체가 바뀌지 않는 한 다시 읽을 필요 없다 — 이 표를 기준으로 실제 프로젝트 파일을 대조한다.

---

## 1. 점검 항목

### day1

| # | 산출물 | 확인 방법 |
|---|---|---|
| 1 | 프로젝트 골격 | `config.py`, `requirements.txt` 존재 + `catalog/`·`pipeline/`·`outputs/`·`fonts/` 폴더 존재 |
| 2 | 지표 카탈로그 | `catalog/metrics_catalog.json` 존재, `_meta.항목_개수` 값 확인 (기준 17종) |
| 3 | 스키마 카탈로그 | `catalog/schema_catalog.json` 존재, `_meta.항목_개수` 확인 (기준 12종) |
| 4 | 앱 1~2단계 | `app.py`에 1단계 파일 업로드 위젯, 2단계 판정 렌더링(`render_step2`) 존재 |
| 5 | 판정 모듈 | `pipeline/profile.py` 존재, `judge_table`·`judge_metrics` 함수 존재 |
| 6 | 계산 모듈 | `pipeline/calculate.py` 존재, `load_staging`·`calculate` 함수 존재 |
| 7 | 실행 기록 | `outputs/run_*/` 중 `run_log.json`+`metrics.csv`가 함께 있는 폴더 1개 이상 |

### day2

| # | 산출물 | 확인 방법 |
|---|---|---|
| 1 | 전월 대비 계산 | `pipeline/compare.py` 존재, `compare`·`calc_previous` 함수 존재 |
| 2 | 검증 모듈 | `pipeline/validate.py` 존재, `validate_all` 함수 존재 (검증 5종 호출하는지) |
| 3 | 대시보드 | `app.py`에 4단계 렌더링(`render_step4`) 존재 — 지표 카드 + 표 |
| 4 | 추이 차트 | `pipeline/charts.py` 존재, `build_trend` 함수 존재 |
| 5 | 게이트 2 | `app.py`에 5단계 확인 게이트(`render_step5`, 체크박스 4개) 존재 |
| 6 | 실행 기록 확장 | `outputs/run_*/` 중 `validation.json`+`comparison.csv`가 있는 폴더 1개 이상 |

### day3

| # | 산출물 | 확인 방법 |
|---|---|---|
| 1 | 리포트 생성 모듈 | `pipeline/report.py` 존재, `build_report` 함수 존재, 8장 구조(`section_1`~`section_8`) 확인 |
| 2 | 문장 생성 규칙 | `pipeline/phrasing.py` 존재, `fmt_value`·`fmt_change`·`check_forbidden` 함수 존재 |
| 3 | 인사이트 인용 | `catalog/insights_catalog.json` 존재 |
| 4 | 리포트 마크다운 | `outputs/run_*/report.md`가 있는 폴더 1개 이상 |
| 5 | 한글 폰트 | `fonts/` 안에 `NotoSansKR-*.ttf`(또는 `.otf`) 파일 존재 |
| 6 | 리포트 PDF | `outputs/run_*/report.pdf`가 있는 폴더 1개 이상 + PDF를 만드는 모듈(`pipeline/*.py`에서 `fpdf` import) 존재 |
| 7 | 화면 렌더링 | `app.py` 6단계에 리포트 미리보기 존재. **다운로드 버튼**(`st.download_button`)까지 있는지 별도 확인 |

### day4

| # | 산출물 | 확인 방법 |
|---|---|---|
| 1 | 사람 작성분 병합 | `pipeline/manual_sections.py` 존재, `load_manual`·`merge_into_report`·`save_manual` 함수 존재 |
| 2 | 이메일 초안 모듈 | `pipeline/email_draft.py` 존재, `build_email` 함수 존재 |
| 3 | 이메일 HTML | `outputs/run_*/`에 이메일 본문 HTML 파일(`email.html` 또는 `email_draft.html` 등 역할이 같은 파일)이 있는 폴더 1개 이상 |
| 4 | 게이트 3 | `app.py`에 8단계 발송 확정 렌더링(`render_step8`) 존재 + `outputs/run_*/`에 `APPROVED`(또는 `APPROVED.json`) 마커가 있는 폴더 1개 이상 |
| 5 | 파이프라인 CLI | `run_pipeline.py`(프로젝트 루트) 존재, `--file` 인자로 1~7단계를 실행하는지 확인 |
| 6 | 재현성 검증 | `tests/test_reproducible.py` 존재, `pytest tests/`로 수집되는지 확인 |
| 7 | SMTP 자리 표시 | `pipeline/send.py` 존재 (8주차에 채울 빈 함수 자리) |
| 8 | 이식 안내 | 프로젝트 루트 `README.md` 존재 |

---

## 2. 판정 기준

| 표시 | 언제 |
|---|---|
| ✅ | 통과 조건을 충족 |
| ⚠️ | 역할에 해당하는 것은 있으나 일부만 충족(예: 폴더는 있는데 파일이 비어 있음) |
| ❌ | 역할에 해당하는 것이 아예 없음 |

이름이 정확히 일치하는지로 판정하지 않는다 — 역할이 같은 파일·함수가 있으면 통과로 본다(예: `email.html`이 아니라 `email_draft.html`이어도 이메일 본문 HTML 역할이면 ✅).

---

## 3. 출력 형식 — 결과표

```
[auto-report-02 진행 현황 — <대상>]

### Day1
✅ <산출물명> — <확인한 근거 한 줄>
...

### Day2
...

요약: ✅ N개 · ⚠️ N개 · ❌ N개 (Day1~4 전체 <합계>종 중)
```

---

## 4. 다음 진행 가능 작업 (반드시 출력할 것)

결과표 아래에, ❌·⚠️ 항목만 골라 **Day 순서·표 번호 순서대로** 번호를 새로 매겨 나열한다. 각 항목은 사용자가 추가 설명 없이 "1번 해줘"라고만 말해도 바로 착수할 수 있을 만큼 구체적으로 쓴다 — 무엇을 어느 파일에 만들지, 참고할 CLAUDE.md/DESIGN.md 절이 있으면 함께 적는다.

형식 예시:

```
## 다음 진행 가능 작업

1. **fonts/NotoSansKR-*.ttf 준비** — Noto Sans KR을 서브셋해 fonts/ 폴더에 넣는다. (CLAUDE.md 7절 하드 제약: Malgun Gothic 재배포 불가)
2. **PDF 생성 모듈** — pipeline/report.py의 build_report() 결과를 fpdf2 + 위 폰트로 outputs/run_*/report.pdf에 만든다. 차트 이미지는 넣지 않는다(kaleido 불안정, CLAUDE.md 7절).
3. **app.py 6단계 다운로드 버튼** — 리포트 미리보기 옆에 report.md·report.pdf 다운로드 버튼(st.download_button)을 추가한다.
4. **pipeline/send.py** — 8주차에 SMTP를 붙일 빈 함수 자리만 만든다. 지금은 아무것도 보내지 않는다(CLAUDE.md 5-3절).
5. **README.md** — 이 프로젝트를 수강생 본인 프로젝트로 이식하는 안내 문서.
```

모든 항목이 ✅면 이 절 대신 "Day1~4 산출물 전부 완료됨"만 한 줄 출력한다.

마지막 줄에 반드시 이 안내를 붙인다:

> 번호만 말하면(예: "1", "1·2") 그 항목부터 추가 설명 없이 바로 시작합니다. "전체 진행"이라고 하면 위 순서대로 전부 진행합니다.

---

## 5. 유의

- 이 점검은 구조만 확인한다. ✅는 "완성도가 높다"가 아니라 "만들어야 할 역할이 이미 있다"는 뜻이다.
- 파일 존재 확인에는 Glob/Read를, 함수 존재 확인에는 Grep을 쓴다. 실제로 실행해보거나(BigQuery 호출 등) 코드 품질을 평가하지 않는다 — 이 명령은 몇 초 안에 끝나야 한다.
