"""Daily Korean proverb message for KakaoTalk's My Chatroom."""

from __future__ import annotations

import json
import os
import random
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from google import genai
from google.genai import types

BASE_DIR = Path(__file__).resolve().parent
PROVERBS_CORPUS_PATH = BASE_DIR / "data" / "proverbs_krv.json"
PROVERBS_HISTORY_PATH = BASE_DIR / "docs" / "proverbs.json"

SEOUL = ZoneInfo("Asia/Seoul")
MAX_MESSAGE_LENGTH = 200
MAX_VERSE_LENGTH = 85
CANDIDATE_POOL_SIZE = 30
RECENT_EXCLUSION_DAYS = 60
HISTORY_LINK_MESSAGE = "지난 잠언 기록 보기:\nhttps://run-teller.web.app/proverbs"
PAGES_URL = "https://run-teller.web.app/proverbs"
KAKAO_TOKEN_URL = "https://kauth.kakao.com/oauth/token"
KAKAO_SEND_URL = "https://kapi.kakao.com/v2/api/talk/memo/default/send"

COURIER_DEFAULT_WORKER_URL = "https://courier-432042457678.asia-northeast3.run.app"
COURIER_DEFAULT_RECIPIENTS = ["ME", "EUNMI", "YUJU", "MOTHER", "FATHER_IN_LAW", "MOTHER_IN_LAW"]
COURIER_OWNER = "jinugkim"
COURIER_REPO = "courier"
COURIER_PROJECT = "morning-proverb"
RUN_TELLER_PROVERB_URL = os.environ.get("RUN_TELLER_PROVERB_URL", "https://run-teller.web.app/api/fcm/proverb")


def send_via_runteller_fcm(
    message: str,
    proverb_date: str,
    link_url: str = PAGES_URL,
    recipients: list[str] | None = None,
) -> bool:
    """Optionally forward the daily proverb to Run-Teller Android FCM push alongside KakaoTalk."""
    sync_token = os.environ.get("RUN_TELLER_SYNC_TOKEN", "").strip()
    if not sync_token:
        return False
    proverb_url = os.environ.get("RUN_TELLER_PROVERB_URL", RUN_TELLER_PROVERB_URL).strip()
    if not proverb_url:
        return False

    user_map = {"YUJU": "YUJOO"}
    user_ids = [user_map.get(r.upper(), r.upper()) for r in recipients] if recipients else None
    clean_body = message.strip()
    if clean_body.startswith("[오늘의 잠언]"):
        clean_body = clean_body[len("[오늘의 잠언]"):].strip()
    payload: dict[str, Any] = {
        "title": "🌅 오늘의 아침 잠언",
        "body": clean_body,
        "link_url": link_url,
        "proverb_date": proverb_date,
    }
    if user_ids:
        payload["user_ids"] = user_ids

    try:
        resp = requests.post(
            proverb_url,
            headers={
                "Authorization": f"Bearer {sync_token}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
        if resp.ok:
            print(f"Run-Teller FCM 푸시 발송 결과: {resp.text[:200]}")
            return True
        print(f"WARN: Run-Teller FCM 푸시 실패 ({resp.status_code}): {resp.text[:200]}", file=sys.stderr)
    except Exception as exc:
        print(f"WARN: Run-Teller FCM 푸시 예외: {exc}", file=sys.stderr)
    return False


def has_courier_config() -> bool:
    """Return True if Courier tokens or dispatch tokens are available in the environment."""
    return bool(
        (os.environ.get("COURIER_WORKER_URL") and (os.environ.get("COURIER_SYNC_TOKEN") or os.environ.get("KAKAO_SYNC_TOKEN")))
        or os.environ.get("COURIER_DISPATCH_TOKEN")
        or os.environ.get("COURIER_SYNC_TOKEN")
    )


def send_via_courier(
    message: str,
    request_id: str,
    link_url: str = PAGES_URL,
    button_title: str = "지난 잠언 보기",
    recipients: list[str] | None = None,
) -> bool:
    """Deliver a message to family recipients via the central Courier service."""
    if recipients is None:
        recipients_env = os.environ.get("COURIER_RECIPIENTS", "").strip()
        if recipients_env:
            try:
                recipients = json.loads(recipients_env)
            except Exception:
                recipients = [r.strip().upper() for r in recipients_env.split(",") if r.strip()]
        else:
            recipients = COURIER_DEFAULT_RECIPIENTS

    # 1. Cloudflare Worker direct send (Fast path: < 0.3s)
    worker_url = (
        os.environ.get("COURIER_WORKER_URL")
        or os.environ.get("KAKAO_SYNC_URL")
        or COURIER_DEFAULT_WORKER_URL
    ).strip().rstrip("/")
    sync_token = (
        os.environ.get("COURIER_SYNC_TOKEN")
        or os.environ.get("KAKAO_SYNC_TOKEN")
        or ""
    ).strip()

    if worker_url and sync_token:
        try:
            worker_payload = {
                "request_id": request_id,
                "project": COURIER_PROJECT,
                "message": message,
                "recipients": recipients,
                "link_url": link_url,
                "button_title": button_title,
            }
            res = requests.post(
                f"{worker_url}/internal/send",
                headers={"Authorization": f"Bearer {sync_token}", "Content-Type": "application/json"},
                json=worker_payload,
                timeout=15,
            )
            if res.status_code == 200:
                print(f"Cloudflare Worker 직접 전송 성공 (HTTP 200, request_id: {request_id})")
                return True
            print(
                f"Cloudflare Worker 직접 전송 실패 (HTTP {res.status_code}): {res.text}, GitHub dispatch로 대체합니다.",
                file=sys.stderr,
            )
        except Exception as exc:
            print(f"Cloudflare Worker 직접 전송 예외 ({exc}), GitHub dispatch로 대체합니다.", file=sys.stderr)

    # 2. Fall back to GitHub repository_dispatch
    token = (
        os.environ.get("COURIER_DISPATCH_TOKEN")
        or os.environ.get("GH_PAT")
        or ""
    ).strip()
    if not token:
        raise RuntimeError("Courier 전송에 필요한 토큰(COURIER_SYNC_TOKEN 또는 COURIER_DISPATCH_TOKEN)이 설정되지 않았습니다.")

    dispatch_url = f"https://api.github.com/repos/{COURIER_OWNER}/{COURIER_REPO}/dispatches"
    payload = {
        "event_type": "send-kakao-msg",
        "client_payload": {
            "request_id": request_id,
            "project": COURIER_PROJECT,
            "message": message,
            "recipients": recipients,
            "link_url": link_url,
            "button_title": button_title,
        },
    }
    response = requests.post(
        dispatch_url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        json=payload,
        timeout=20,
    )
    response.raise_for_status()
    print(f"Courier GitHub repository_dispatch 트리거 성공 (request_id: {request_id})")
    return True

# Keep local development convenient while preserving injected CI secrets.
load_dotenv()


def get_weather() -> str:
    try:
        response = requests.get(
            "https://wttr.in/Seoul?format=%C+%t", timeout=10,
            headers={"User-Agent": "daily-context-proverb/1.0"},
        )
        response.raise_for_status()
        weather = response.text.strip()
        return weather if weather else "상쾌한 아침"
    except requests.RequestException as exc:
        print(f"Weather lookup failed; using default: {exc}")
        return "상쾌한 아침"


def load_proverbs_corpus(corpus_path: Path = PROVERBS_CORPUS_PATH) -> dict[str, str]:
    """Load the verified Korean Revised Version (개역한글) Proverbs 1-31 corpus."""
    raw = json.loads(corpus_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not raw:
        raise RuntimeError(f"Invalid or empty Proverbs corpus: {corpus_path}")
    corpus: dict[str, str] = {}
    for ref, text in raw.items():
        if not isinstance(ref, str) or not re.fullmatch(r"\d+:\d+", ref):
            raise RuntimeError(f"Invalid verse key in corpus: {ref!r}")
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError(f"Empty verse text for {ref} in corpus")
        corpus[ref] = " ".join(text.split()).strip()
    return corpus


def get_recent_proverb_refs(
    limit: int = RECENT_EXCLUSION_DAYS,
    record_path: Path = PROVERBS_HISTORY_PATH,
) -> list[str]:
    """Retrieve recently used proverb 'chapter:verse' refs to prevent repetitive verses."""
    try:
        records = json.loads(record_path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            return []
        recent: list[str] = []
        for item in records[:limit]:
            scripture = item.get("scripture", "")
            match = re.search(r"잠언\s*(\d+)\s*장\s*(\d+)\s*절", scripture)
            if match:
                recent.append(f"{int(match.group(1))}:{int(match.group(2))}")
        return list(dict.fromkeys(recent))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def select_candidate_verses(
    corpus: dict[str, str],
    recent_refs: list[str],
    date: datetime,
    pool_size: int = CANDIDATE_POOL_SIZE,
    max_verse_length: int = MAX_VERSE_LENGTH,
    attempt: int = 0,
) -> list[tuple[str, str]]:
    """Select a diverse pool of unused, length-fitting canonical Proverbs verses."""
    recent_set = set(recent_refs)
    eligible = [
        (ref, text)
        for ref, text in corpus.items()
        if ref not in recent_set and len(text) <= max_verse_length
    ]
    if not eligible:
        eligible = [(ref, text) for ref, text in corpus.items() if len(text) <= max_verse_length]
    if not eligible:
        eligible = list(corpus.items())

    rng = random.Random(f"{date.date().isoformat()}:attempt:{attempt}")
    rng.shuffle(eligible)
    return eligible[:pool_size]


def format_proverb_message(ref: str, verse_text: str, encouragement: str) -> str:
    """Assemble the final message directly from canonical corpus text so verses cannot be altered."""
    chapter, verse = ref.split(":")
    return f'[오늘의 잠언]\n"{verse_text}" (잠언 {chapter}장 {verse}절)\n- {encouragement.strip()}'


def validate_encouragement(encouragement: str) -> tuple[bool, str]:
    """Validate LLM-generated encouragement against noise, leaks, and formatting issues."""
    text = encouragement.strip()
    if not text:
        return False, "empty encouragement"
    if "\n" in text or "\r" in text:
        return False, "multiline encouragement"
    if len(text) < 12:
        return False, "encouragement too short"
    if any(ch in text for ch in ('"', "'", "“", "”", "‘", "’", "<", ">")):
        return False, "contains quotes or angle brackets"
    if text.startswith("-") or "[오늘의 잠언]" in text or re.search(r"잠언\s*\d+\s*장", text):
        return False, "contains duplicated header/citation"
    if re.search(r"[A-Za-z]", text):
        return False, "contains Latin characters"
    if re.search(r"(?<![0-9])\d+(?![0-9]|월|일|시|분|도|년)", text):
        return False, "contains stray digit noise"
    if any(leak in text for leak in ("대신 ", "수정:", "죄송", "다시 작성")):
        return False, "contains self-correction leak"
    return True, "ok"


def parse_gemini_selection(raw_text: str) -> tuple[str, str] | None:
    """Parse JSON {'ref': 'X:Y', 'encouragement': '...'} returned by Gemini."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    ref = str(payload.get("ref", "")).strip()
    encouragement = str(payload.get("encouragement", "")).strip()
    if not ref or not encouragement:
        return None
    return ref, encouragement


def generate_message(date: datetime, weather: str) -> str:
    corpus = load_proverbs_corpus()
    recent_refs = get_recent_proverb_refs(limit=RECENT_EXCLUSION_DAYS)
    weekday = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")[date.weekday()]

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    primary_model = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash"
    model_candidates = list(dict.fromkeys([primary_model, "gemini-flash-latest"]))

    system_instruction = (
        "당신은 한국어 아침 묵상 메시지 작성 도우미입니다. "
        "반드시 제공된 [후보 잠언 목록]에서만 오늘 날씨·요일·아침 인사에 가장 잘 어울리는 구절 1개의 ref를 선택하고, "
        "그 구절의 의미와 오늘 상황을 자연스럽게 잇는 따뜻한 한국어 응원 문장 1~2문장(30~70자 내외)을 작성하세요. "
        "성경 구절 원문을 새로 쓰거나 수정하지 말고, 응원 문장에는 따옴표·줄바꿈·영어·장절 표기·불필요한 숫자를 넣지 마세요. "
        '응답은 반드시 JSON 객체 {"ref": "장:절", "encouragement": "응원 문장"} 형식만 출력하세요.'
    )

    last_candidates: list[tuple[str, str]] = []
    for attempt in range(3):
        candidates = select_candidate_verses(corpus, recent_refs, date, attempt=attempt)
        last_candidates = candidates
        candidate_map = dict(candidates)
        candidate_lines = "\n".join(f"{ref} | {text}" for ref, text in candidates)
        prompt = (
            f"오늘 상황: {date.month}월 {date.day}일 {weekday}, 서울 날씨: {weather}\n\n"
            f"[후보 잠언 목록]\n{candidate_lines}\n\n"
            "위 후보 중 아침 인사로 은혜롭고 긍정적인 1개의 ref를 고르고, "
            "전체 최종 메시지([오늘의 잠언] + 원문 + 출처 + 응원 문장)가 200자 이내에 들어가도록 "
            "짧고 따뜻한 응원 문장을 JSON으로 반환해 주세요."
        )
        try:
            response = None
            used_model = None
            last_err = None
            for idx, candidate_model in enumerate(model_candidates):
                try:
                    response = client.models.generate_content(
                        model=candidate_model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=system_instruction,
                            response_mime_type="application/json",
                            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW),
                            max_output_tokens=512,
                        ),
                    )
                    used_model = candidate_model
                    break
                except Exception as model_exc:
                    last_err = model_exc
                    err_low = str(model_exc).lower()
                    if idx < len(model_candidates) - 1 and any(k in err_low for k in ("404", "not_found", "not found", "deprecated")):
                        print(
                            f"WARN: Gemini model {candidate_model} unavailable ({model_exc}); "
                            f"falling back to {model_candidates[idx + 1]}",
                            file=sys.stderr,
                        )
                        continue
                    raise
            if response is None:
                if last_err is not None:
                    raise last_err
                continue

            candidate = response.candidates[0] if response.candidates else None
            finish_reason = str(getattr(candidate, "finish_reason", "")).upper()
            if "MAX_TOKENS" in finish_reason:
                print(f"Gemini hit MAX_TOKENS on {used_model}; retry {attempt + 1}/3")
                continue

            parsed = parse_gemini_selection(response.text or "")
            if not parsed:
                print(f"Gemini returned unparseable JSON on {used_model}; retry {attempt + 1}/3")
                continue

            ref, encouragement = parsed
            if ref not in candidate_map:
                print(f"Gemini selected out-of-pool ref {ref!r} on {used_model}; retry {attempt + 1}/3")
                continue

            valid_enc, reason = validate_encouragement(encouragement)
            if not valid_enc:
                print(f"Gemini encouragement rejected ({reason}) on {used_model}; retry {attempt + 1}/3")
                continue

            message = format_proverb_message(ref, candidate_map[ref], encouragement)
            if len(message) > MAX_MESSAGE_LENGTH:
                print(
                    f"Assembled message too long ({len(message)}/{MAX_MESSAGE_LENGTH} chars) "
                    f"on {used_model}; retry {attempt + 1}/3"
                )
                continue

            print(f"Gemini model succeeded: {used_model} (ref={ref}, attempt={attempt + 1})")
            return message
        except Exception as exc:
            print(f"Gemini request failed; retry {attempt + 1}/3: {exc}", file=sys.stderr)

    # Non-repeating canonical fallback if Gemini API fails all retries.
    fallback_ref, fallback_text = (
        last_candidates[0] if last_candidates else select_candidate_verses(corpus, recent_refs, date, pool_size=1)[0]
    )
    print(f"WARN: Using canonical corpus fallback (ref={fallback_ref})", file=sys.stderr)
    return format_proverb_message(
        fallback_ref,
        fallback_text,
        "오늘도 지혜와 평안으로 힘찬 하루를 시작하세요.",
    )


def refresh_kakao_token(refresh_token: str, rest_api_key: str) -> tuple[str, str | None]:
    form = {
        "grant_type": "refresh_token",
        "client_id": rest_api_key,
        "refresh_token": refresh_token,
    }
    client_secret = os.getenv("KAKAO_CLIENT_SECRET")
    if client_secret:
        form["client_secret"] = client_secret
    response = requests.post(KAKAO_TOKEN_URL, data=form, timeout=20)
    if not response.ok:
        error = response.text.replace(refresh_token, "[REDACTED]")
        raise RuntimeError(f"Kakao token refresh failed ({response.status_code}): {error}")
    result = response.json()
    access_token = result.get("access_token")
    if not access_token:
        raise RuntimeError(f"Kakao token refresh response omitted access_token: {result}")
    return access_token, result.get("refresh_token")


def send_kakao_message(access_token: str, message: str) -> None:
    if len(message) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Kakao message exceeds {MAX_MESSAGE_LENGTH} characters")
    repository_url = f"https://github.com/{os.getenv('GITHUB_REPOSITORY', '')}".rstrip("/")
    template = {
        "object_type": "text",
        "text": message,
        "link": {"web_url": repository_url, "mobile_web_url": repository_url},
        "button_title": "GitHub",
    }
    response = requests.post(
        KAKAO_SEND_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        data={"template_object": json.dumps(template, ensure_ascii=False)},
        timeout=20,
    )
    if not response.ok:
        error = response.text.replace(access_token, "[REDACTED]")
        raise RuntimeError(f"Kakao message send failed ({response.status_code}): {error}")
    print("KakaoTalk message sent.")


def record_proverb(date: datetime, message: str) -> None:
    """Record only the date and cited proverb line for the public Pages table."""
    scripture = next(
        (line.strip() for line in message.splitlines() if re.search(r"\(\s*잠언\s*\d+\s*장\s*\d+\s*절\s*\)", line)),
        None,
    )
    if not scripture:
        print("Could not find a cited proverb line; skipping public history update.", file=sys.stderr)
        return

    record_path = PROVERBS_HISTORY_PATH
    record_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        records = json.loads(record_path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            records = []
    except (FileNotFoundError, json.JSONDecodeError):
        records = []

    day = date.date().isoformat()
    record = {"date": day, "scripture": scripture}
    records = [item for item in records if item.get("date") != day]
    records.append(record)
    records.sort(key=lambda item: item.get("date", ""), reverse=True)
    record_path.write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def configured_accounts() -> list[tuple[str, str]]:
    """Prefer individually named family tokens; retain the legacy token list."""
    family = (
        ("본인", "KAKAO_REFRESH_TOKEN_ME", None),
        ("배우자", "KAKAO_REFRESH_TOKEN_WIFE", None),
        ("딸", "KAKAO_REFRESH_TOKEN_DAUGHTER", None),
        ("어머니", "KAKAO_REFRESH_TOKEN_MOTHER", None),
        ("장인", "KAKAO_REFRESH_TOKEN_FATHER_IN_LAW", "KAKAO_SKIP_FATHER_IN_LAW"),
        ("장모님", "KAKAO_REFRESH_TOKEN_MOTHER_IN_LAW", "KAKAO_SKIP_MOTHER_IN_LAW"),
    )
    family_values = [(name, secret, skip_env, os.getenv(secret, "").strip()) for name, secret, skip_env in family]
    if any(value for _, _, _, value in family_values):
        accounts = []
        for name, _, skip_env, token in family_values:
            if skip_env and os.getenv(skip_env, "").strip().lower() in {"1", "true", "yes", "on"}:
                print(f"Skipping {name} account (temporarily disabled).")
                continue
            if token:
                accounts.append((name, token))
        return accounts

    # Backward compatibility: JSON array is preferred; comma/newline-separated
    # values are also accepted to make migration from older workflows easier.
    legacy = os.getenv("KAKAO_REFRESH_TOKENS", "").strip()
    if legacy:
        try:
            parsed = json.loads(legacy)
            values = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            values = legacy.replace("\n", ",").split(",")
        return [(f"legacy-{index}", str(value).strip()) for index, value in enumerate(values, 1) if str(value).strip()]

    # Also accept the single-account secret used by the initial version.
    single = os.getenv("KAKAO_REFRESH_TOKEN", "").strip()
    return [("본인", single)] if single else []


def main() -> None:
    now = datetime.now(SEOUL)
    test_mode = os.getenv("KAKAO_TEST_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
    proverb_message = (
        "[수신 확인] 카카오톡 메시지를 정상적으로 받을 수 있습니다."
        if test_mode
        else generate_message(now, get_weather())
    )
    print(f"Generated message ({len(proverb_message)} chars):\n{proverb_message}")

    if has_courier_config():
        print("중앙 라우터(Courier)를 통해 카카오톡 메시지를 발송합니다.")
        target = os.getenv("KAKAO_TARGET_ACCOUNT", "").strip().lower()
        target_map = {
            "me": ["ME"],
            "wife": ["EUNMI"],
            "daughter": ["YUJU"],
            "mother": ["MOTHER"],
            "father_in_law": ["FATHER_IN_LAW"],
            "mother_in_law": ["MOTHER_IN_LAW"],
        }
        recipients = target_map.get(target, COURIER_DEFAULT_RECIPIENTS)

        request_id = (
            f"morning-proverb:test:{int(now.timestamp())}"
            if test_mode
            else f"morning-proverb:{now.strftime('%Y-%m-%d')}"
        )
        try:
            send_via_courier(
                message=proverb_message,
                request_id=request_id,
                link_url=PAGES_URL,
                button_title="지난 잠언 보기",
                recipients=recipients,
            )
            print(f"Courier 발송 완료 (수신자: {recipients}, request_id: {request_id})")
            send_via_runteller_fcm(
                message=proverb_message,
                proverb_date=now.strftime("%Y-%m-%d"),
                link_url=PAGES_URL,
                recipients=recipients,
            )
        except Exception as exc:
            print(f"ERROR: Courier delivery failed: {exc}", file=sys.stderr)
            raise

        if not test_mode:
            record_proverb(now, proverb_message)
        return

    accounts = configured_accounts()
    target = os.getenv("KAKAO_TARGET_ACCOUNT", "").strip()
    target_names = {
        "me": "본인",
        "wife": "배우자",
        "daughter": "딸",
        "mother": "어머니",
        "father_in_law": "장인",
        "mother_in_law": "장모님",
    }
    if target:
        if target not in target_names:
            raise ValueError(f"Unknown Kakao recipient selection: {target}")
        target_name = target_names[target]
        accounts = [(name, token) for name, token in accounts if name == target_name]
        if not accounts:
            raise RuntimeError(f"No refresh token configured for selected recipient: {target_name}")
    if not accounts:
        raise RuntimeError("No Kakao refresh token configured. Add a family token secret.")

    rest_api_key = os.environ["KAKAO_REST_API_KEY"]
    self_access_token: str | None = None
    failures: list[str] = []
    rotated_accounts: list[str] = []
    delivered = False

    for account_name, refresh_token in accounts:
        try:
            access_token, rotated_refresh_token = refresh_kakao_token(refresh_token, rest_api_key)
            if account_name == "본인":
                self_access_token = access_token
            if rotated_refresh_token:
                rotated_accounts.append(account_name)
                print(f"WARNING: Kakao returned a rotated refresh token for {account_name}; update its GitHub Secret manually.")
            send_kakao_message(access_token, proverb_message)
            delivered = True
            print(f"{'Test' if test_mode else 'Proverb'} sent to {account_name} account.")
            if not test_mode:
                send_kakao_message(access_token, HISTORY_LINK_MESSAGE)
                print(f"History link sent to {account_name} account.")
        except Exception as exc:
            # Continue so one expired family token cannot block other recipients.
            failures.append(account_name)
            print(f"ERROR: Kakao delivery failed for {account_name}: {exc}", file=sys.stderr)

    if delivered and not test_mode:
        record_proverb(now, proverb_message)

    notices = []
    if rotated_accounts and not test_mode:
        notices.append(
            f"[토큰 갱신 안내] {', '.join(rotated_accounts)} 계정의 Kakao refresh token이 교체되었습니다. "
            "해당 GitHub Secret을 새 토큰으로 수동 갱신해 주세요. 토큰 값은 로그에 표시하지 않았습니다."
        )
    if failures and not test_mode:
        notices.append(f"[발송 오류 안내] 다음 계정의 잠언 메시지 발송에 실패했습니다: {', '.join(failures)}. Actions 로그를 확인해 주세요.")
    if failures:
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as summary:
                summary.write("\n### Kakao 발송 실패 계정\n\n")
                summary.write("| 계정 | 결과 |\n| --- | --- |\n")
                for account_name in failures:
                    summary.write(f"| {account_name} | 발송 실패 (세부 내용은 Actions 로그 참고) |\n")
    if notices and self_access_token:
        for notice in notices:
            try:
                send_kakao_message(self_access_token, notice)
            except Exception as exc:
                print(f"Could not send technical notice to own account: {exc}", file=sys.stderr)
    elif notices:
        print("WARNING: Could not send technical notice to own account because the own account token was unavailable.")

    if failures:
        raise RuntimeError(f"Kakao delivery failed for {len(failures)} account(s): {', '.join(failures)}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Daily proverb workflow failed: {exc}", file=sys.stderr)
        raise
