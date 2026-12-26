# morning-proverb

매일 아침 07:00(한국 표준시 KST)에 서울 날씨(`wttr.in`)와 날짜·요일을 반영해 개역한글(1961) 정본 잠언 구절과 짧은 묵상 응원 문구를 조합하고, 중앙 카카오톡 라우터(`courier`) 및 `run-teller` FCM으로 가족에게 전달하는 자동화 파이프라인입니다.

## 동작 흐름

1. **정시 트리거**: GCP Cloud Scheduler(`morning-proverb-daily`, `asia-northeast3`, `0 7 * * *` KST)가 GitHub Actions `daily-proverb.yml`을 `workflow_dispatch`로 호출합니다. GitHub Actions UI에서 수동 실행도 가능합니다.
2. **날씨 조회**: `wttr.in`에서 서울 날씨를 조회합니다. 조회 실패 시 `상쾌한 아침`을 기본값으로 사용합니다.
3. **정본 잠언 선택 및 응원 문구 생성**:
   - `data/proverbs_krv.json`(개역한글 1961 잠언 1~31장 전체 915절)에서 최근 60일(`docs/proverbs.json`) 이내 발송된 구절을 제외하고 30개 후보 풀을 추출합니다.
   - Gemini(`gemini-3.8-flash`, 실패 시 `gemini-flash-latest` 폴백, `ThinkingLevel.LOW`, JSON 출력)로 `ref`와 응원 문구만 생성하고, 최종 성경 본문은 코드가 `data/proverbs_krv.json` 원문에서 직접 조립합니다(200자 제한 검증, 최대 3회 재시도 및 미사용 정본 폴백).
4. **알림 발송**:
   - **카카오톡 (`courier` 중앙 라우터)**: `ME`, `EUNMI`, `YUJU`, `MOTHER`, `FATHER_IN_LAW`, `MOTHER_IN_LAW` 6인에게 발송합니다. 1순위로 Cloud Run `POST /internal/send`를 호출하고, 미설정 시 GitHub `repository_dispatch`(`jinugkim/courier`)로 폴백합니다.
   - **Android FCM (`run-teller`)**: `RUN_TELLER_SYNC_TOKEN`이 설정된 경우 `https://run-teller.web.app/api/fcm/proverb`로 푸시 알림과 아카이브를 함께 동기화합니다.
5. **히스토리 기록 및 배포**:
   - 발송 성공 시 날짜와 잠언 구절·장절을 `docs/proverbs.json`에 기록해 저장소에 커밋합니다(같은 날짜 재실행 시 중복 추가 없이 갱신).
   - `.github/workflows/pages.yml`이 `docs/` 정적 페이지(`docs/index.html`)를 GitHub Pages로 배포하며, 메시지 내 기록 링크는 `https://run-teller.web.app/proverbs`를 가리킵니다.

## GitHub 설정

저장소의 **Settings → Secrets and variables → Actions**에서 아래 항목을 구성합니다. 카카오 OAuth 리프레시 토큰은 `courier`가 Cloud Firestore에서 중앙 관리하므로 본 저장소에 개별 저장하지 않습니다.

| 이름 | 구분 | 설명 |
| --- | --- | --- |
| `GEMINI_API_KEY` | Secret | Google AI Studio API 키 (`gemini-3.8-flash`) |
| `COURIER_SYNC_TOKEN` | Secret | `courier` `SEND_ONLY_TOKENS` 발송 전용 최소 권한 토큰 |
| `COURIER_DISPATCH_TOKEN` | Secret | 예비 경로(`repository_dispatch`)용 GitHub 토큰 (`GH_PAT` 폴백 지원) |
| `RUN_TELLER_SYNC_TOKEN` | Secret | `run-teller` FCM 푸시(`POST /api/fcm/proverb`) 연동 토큰 |
| `COURIER_WORKER_URL` | Variable | `courier` Cloud Run 기본 URL (`https://courier-432042457678.asia-northeast3.run.app`) |
| `RUN_TELLER_PROVERB_URL` | Variable | `run-teller` FCM 엔드포인트 (기본값: `https://run-teller.web.app/api/fcm/proverb`) |

## 수동 실행

GitHub 저장소의 **Actions → Daily Proverb → Run workflow**에서 수동 실행할 수 있습니다.

- `recipient`: `all`, `me`, `wife`, `daughter`, `mother`, `father_in_law`, `mother_in_law` 중 선택 (기본값 `all`).
- `test_mode`: `true`로 설정하면 선택한 계정에 `[수신 확인]` 메시지 1건만 발송하며 `docs/proverbs.json`을 수정하지 않습니다.

## 로컬 실행 및 품질 게이트

독립 `.venv`(Python 3.11) 환경에서 의존성 설치·실행·검증을 수행합니다. CI는 `.github/workflows/ci.yml`(`@v7`)에서 Ruff → Pyright → pytest를 실행하며, `.github/dependabot.yml`이 주간 의존성 업데이트를 감시합니다.

```bash
# 독립 가상환경 생성 및 패키지 설치
/opt/homebrew/bin/python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt ruff pyright pytest

# 로컬 커밋 훅 최초 1회 활성화 (시크릿 차단 + Ruff + pytest)
git config core.hooksPath .githooks

# 정적 분석 · 타입 검사 · 단위/불변식 테스트
.venv/bin/ruff check . && .venv/bin/pyright --pythonpath .venv/bin/python && .venv/bin/pytest -q

# 로컬 실행 (.env는 Git 제외)
cp .env.example .env
.venv/bin/python main.py
```
