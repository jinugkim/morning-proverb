# morning-proverb AI Context & System State

> 이 파일은 AI 코딩 어시스턴트가 `morning-proverb` 프로젝트의 현 상태, 아키텍처, 스케줄링 방식, 카카오톡 인증 구조를 즉시 파악하도록 돕는 컨텍스트 문서입니다.

---

## 1. 프로젝트 개요 & 목적
- **목적**: 
  - 매일 아침 서울 날씨(`wttr.in`)와 날짜 감성을 기반으로 Google Gemini API(`gemini-3.8-flash`)를 통해 200자 이내의 맞춤형 성경 잠언 및 묵상 메시지를 생성.
  - 가족(본인, 배우자, 딸, 어머니, 장인어른, 장모님)에게 카카오톡 나와의 채팅 메시지로 발송.
  - 발송된 잠언 히스토리를 `docs/proverbs.json`(60일 중복 방지 정본)에 기록하고 `run-teller`(`https://run-teller.web.app/proverbs`) Firestore 아카이브 및 FCM 푸시로 자동 연동.
- **실행 시간**: **매일 아침 07:00 정각 (한국 표준시 KST)**

---

## 2. 아키텍처 & 스케줄링 구조 (★핵심)

```mermaid
flowchart TD
    subgraph 이전_구조["[이전 구조] GitHub Actions 내장 Cron (문제점)"]
        A1["GitHub Actions schedule cron<br>(02:27 KST)"] -->|무료 큐 지연으로 15분~1시간 지연| A2["메시지 늦게 도착"]
    end

    subgraph 현재_구조["[현재 구조] Google Cloud Scheduler 정시 트리거"]
        B1["Google Cloud Scheduler (0 7 * * *)"] -->|매일 07:00 KST 호출| B2["GitHub Actions workflow_dispatch API"]
        B2 --> B3["wttr.in 날씨 조회 + Gemini 3.8 Flash 잠언 생성"]
        B3 --> B4["가족 전원(all) 카카오톡 발송"]
        B4 --> B5["docs/proverbs.json 히스토리 커밋 및 Pages 배포"]
    end
```

- **트리거 인프라**: **Google Cloud Scheduler (단독 트리거)**
  - 작업 이름: `morning-proverb-daily`
  - 리전: `asia-northeast3` (서울)
  - 빈도: `0 7 * * *` (KST 매일 아침 07:00)
  - 호출 대상: `POST https://api.github.com/repos/jinugkim/morning-proverb/actions/workflows/daily-proverb.yml/dispatches`
- **정시성 & 중복 방지**:
  - GitHub Actions 내장 cron은 심한 지연 및 이중 발송을 유발하므로 워크플로에서 완전히 제거됨.
  - Google Cloud Scheduler를 통해 **매일 아침 7시 00분에 1~2분 내로 1회만 정확히 발송**됨.

---

## 3. 카카오톡 발송 구조 (Courier 중앙 라우터 연동)
- **중앙 라우터(`courier`) 연동**:
  - `morning-proverb`는 카카오 OAuth 토큰 관리를 직접 하지 않고, 중앙 카카오톡 라우터 서비스인 `courier`에 발송을 위임함.
  - **1순위 (Fast Path)**: `COURIER_WORKER_URL`과 `COURIER_SYNC_TOKEN`이 구성된 경우 GCP Cloud Run(`https://courier-432042457678.asia-northeast3.run.app/internal/send`) 직접 호출.
  - **2순위 (Fallback)**: `COURIER_DISPATCH_TOKEN`을 통해 GitHub `repository_dispatch` 호출 (`jinugkim/courier`).
- **다중 수신자 발송**:
  - `ME` (본인)
  - `EUNMI` (배우자)
  - `YUJU` (딸)
  - `MOTHER` (어머니)
  - `FATHER_IN_LAW` (장인어른)
  - `MOTHER_IN_LAW` (장모님)
- **외부 API 호출 대응**: `workflow_dispatch` 호출 시 파라미터를 넘기지 않더라도 `recipient`가 `'all'`로 자동 폴백되도록 워크플로에 방어 로직 적용 완료.

---

## 4. 성경 원문 정합성 & 최근 구절 중복 방지 메커니즘 (Ground-Truth Corpus + Dedup Guardrail)
- **문제 해결**: LLM 기억 의존 생성으로 인한 구절 할루시네이션·원문 왜곡·노이즈 문자 삽입 및 인기 구절 반복 발송을 원천 차단.
- **동작 방식**:
  1. 퍼블릭 도메인 정본 **개역한글(1961) 잠언 1~31장 전체 915절**을 `data/proverbs_krv.json`에 내장.
  2. `docs/proverbs.json`에서 최근 60일 이내 발송된 장·절 목록(`get_recent_proverb_refs`)을 제외하고, 200자 제한에 맞는 30개 후보 구절 풀(`select_candidate_verses`)을 코드에서 추출.
  3. Gemini(`gemini-3.8-flash`)는 후보 목록에서 오늘 날씨·요일에 맞는 `ref` 1개와 짧은 한국어 응원 문장(`encouragement`)만 JSON으로 반환.
  4. **최종 성경 구절 본문은 LLM 출력을 쓰지 않고 코드가 `data/proverbs_krv.json` 원문에서 직접 조립(`format_proverb_message`)**하며, 응원 문장의 노이즈 숫자·영문·따옴표·자기수정 누출을 `validate_encouragement`로 검증.
  5. API 장애 시에도 고정 구절 반복 대신 미사용 정본 구절을 선택해 발송.

---

## 5. 핵심 파일 및 역할
- `.github/workflows/daily-proverb.yml`: Cloud Scheduler 또는 수동 실행을 받는 GitHub Actions 워크플로
- `.github/workflows/pages.yml`: `docs/proverbs.json` 변경 시 정적 사이트 배포
- `main.py`: 날씨 조회, 정본 잠언 후보 선택 + Gemini 응원 문구 생성, 카카오톡/FCM 발송, JSON 히스토리 갱신 전체 파이프라인
- `data/proverbs_krv.json`: 개역한글(1961) 잠언 1~31장 전체 915절 정본 원문 코퍼스
- `docs/proverbs.json`: 역대 전송된 잠언 목록 데이터
- `tests/test_proverb_generation.py`: 코퍼스 정합성, 후보 중복 제외, 가드레일 검증, 폴백 단위 테스트
- `tests/test_invariants.py`: Policy-as-Test 불변식 검사(폐기 Gemini 모델 차단, 평문 시크릿 스캔, AST `except Exception: pass` / `subprocess.run(timeout=)` 검증)

---

## 6. 저장소 GitHub Secrets & Variables 레퍼런스
- **Secrets**:
  - `GEMINI_API_KEY`: Google Gemini API 키 (`gemini-3.8-flash` 구동용)
  - `COURIER_SYNC_TOKEN`: Courier `SEND_ONLY_TOKENS` 발송 전용 최소 권한 토큰
  - `COURIER_DISPATCH_TOKEN`: 예비 경로(`repository_dispatch`)용 토큰 (`GH_PAT` 폴백 지원)
  - `RUN_TELLER_SYNC_TOKEN`: `run-teller` FCM 푸시(`POST /api/fcm/proverb`) 연동 토큰
- **Variables**:
  - `COURIER_WORKER_URL`: 중앙 라우터(`courier`) Cloud Run 기본 URL (`POST /internal/send`)
  - `RUN_TELLER_PROVERB_URL`: `run-teller` FCM 엔드포인트 (기본값: `https://run-teller.web.app/api/fcm/proverb`)
*(카카오 OAuth 리프레시 토큰은 `courier`가 Cloud Firestore에서 중앙 관리하므로 본 저장소 Secrets에 개별 저장·갱신하지 않음)*

---

## 7. 결정론적 품질 게이트 & 검증 (독립 `.venv`, Python 3.11)
- **로컬 검증**: `.venv/bin/ruff check . && .venv/bin/pyright --pythonpath .venv/bin/python && .venv/bin/pytest -q`
- **커밋 훅**: 최초 1회 `git config core.hooksPath .githooks` (`.githooks/pre-commit`이 `.env`/시크릿 차단 + `ruff` + `pytest` 자동 실행).
- **CI 및 의존성 감시**: `.github/workflows/ci.yml` (`@v7`, Ruff → Pyright → pytest) 및 `.github/dependabot.yml` (매주 월요일 09:00 KST, `pip` + `github-actions`).
- **재발 방지 원칙**: 운영 버그 수정 시 동일 버그를 차단하는 단위 테스트 1건을 `tests/`에 동반 추가한다.
