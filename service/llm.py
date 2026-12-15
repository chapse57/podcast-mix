"""LLM 부르는 부분. pipeline 은 json(task, system, user, schema) 하나만 쓴다 → 가짜로 갈아 끼울 수 있다.

키(ANTHROPIC_API_KEY)는 시스템 환경 변수로 만들지 않는다(PARALLEL.md 2회차 LLM).
환경 변수가 있으면 그것, 없으면 SERVICE_ENV_FILE(기본: 원래 폴더 secrets/anthropic.env) 에서 그 한 줄만 읽어
os.environ 이 아니라 클라이언트에 바로 넘긴다. 키 값은 로그·오류·health 어디에도 내보내지 않는다.
"""

import json
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MODEL = "claude-haiku-5-5"
MODEL_ENV = "SERVICE_MODEL"
ENV_FILE_ENV = "SERVICE_ENV_FILE"
KEY_NAME = "ANTHROPIC_API_KEY"
TIMEOUT_ENV = "SERVICE_LLM_TIMEOUT"   # 초. 한 번 부를 때(재시도 2번은 SDK 가 따로 한다)
DEFAULT_TIMEOUT = 60.0
# 원래 폴더(podcast-dev). worktree(podcast-dev-xxx) 에서 돌려도 원래 폴더의 서비스 전용 키 파일을 본다.
# DB용 .env 에는 키를 두지 않는다(compose 의 db 컨테이너까지 받게 되므로)
MAIN_DIR = Path(__file__).resolve().parent.parent.parent / "podcast-dev"
DEFAULT_ENV_FILE = MAIN_DIR / "secrets" / "anthropic.env"


class LLMError(Exception):
    """LLM 호출 실패. 메시지는 사람이 읽을 한 줄(키 값은 넣지 않는다). tokens: 실패 전까지 쓴 토큰."""

    def __init__(self, message, tokens=(0, 0)):
        super().__init__(message)
        self.tokens = tokens


@dataclass
class Reply:
    data: dict
    input_tokens: int
    output_tokens: int


def model_name():
    return os.environ.get(MODEL_ENV, "").strip() or DEFAULT_MODEL


def env_file_path():
    p = os.environ.get(ENV_FILE_ENV, "").strip()
    return Path(p) if p else DEFAULT_ENV_FILE


def read_key_from_file(path):
    """KEY=값 줄 하나만 찾는다(export 앞머리, 따옴표 허용). 없거나 못 읽으면 None. 다른 줄은 보지 않고 버린다."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                s = line.strip()
                if s.startswith("export "):
                    s = s[len("export "):].lstrip()
                name, sep, value = s.partition("=")
                if sep and name.strip() == KEY_NAME:
                    value = value.strip()
                    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                        value = value[1:-1]
                    return value or None
    except OSError:
        return None
    return None


def find_key():
    """(키, 어디서). 키가 없으면 (None, 설명). 환경 변수를 만들거나 바꾸지 않는다."""
    v = os.environ.get(KEY_NAME, "").strip()
    if v:
        return v, "환경 변수"
    path = env_file_path()
    v = read_key_from_file(path)
    if v:
        return v, f"파일 {path}"
    return None, f"환경 변수에도 {path} 에도 {KEY_NAME} 없음"


def _usage(resp):
    u = getattr(resp, "usage", None)
    return (int(getattr(u, "input_tokens", 0) or 0), int(getattr(u, "output_tokens", 0) or 0))


class AnthropicLLM:
    """진짜 LLM. client 를 주면 그것을 쓴다(시험용 가짜 클라이언트)."""

    def __init__(self, model=None, client=None, timeout=None, max_tokens=8000):
        self.model = model or model_name()
        self.max_tokens = max_tokens
        self._client = client
        self._given = client is not None      # 시험용 가짜 클라이언트를 받았는가(만든 클라이언트와 구분)
        self._key_where = None                # 클라이언트를 만들 때 키를 찾은 곳
        self._timeout = timeout if timeout is not None else float(os.environ.get(TIMEOUT_ENV) or DEFAULT_TIMEOUT)

    def key_status(self):
        """health 용: (키가 있는가, 어디서/왜 없는지). 값은 돌려주지 않는다."""
        if self._given:
            return True, "주어진 클라이언트"
        key, where = find_key()
        if key is None and self._client is not None:
            return True, f"{self._key_where} (지금은 없음, 이미 만든 클라이언트를 씀)"
        return key is not None, where

    def client(self):
        if self._client is None:
            import anthropic
            key, where = find_key()
            if key is None:
                raise LLMError(f"llm: API 키 없음 ({where})")
            self._client = anthropic.Anthropic(api_key=key, timeout=self._timeout, max_retries=2)
            self._key_where = where
        return self._client

    def json(self, task, system, user, schema):
        """user 글을 보내고 schema 모양의 JSON(dict)을 받는다. 실패는 LLMError('llm: ...')."""
        import anthropic
        client = self.client()
        try:
            resp = client.messages.create(
                model=self.model, max_tokens=self.max_tokens, system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"format": {"type": "json_schema", "schema": schema}},
            )
        except anthropic.APITimeoutError:
            raise LLMError(f"llm: 시간 초과 ({task}, {self._timeout:g}초)") from None
        except anthropic.APIConnectionError as e:
            raise LLMError(f"llm: 접속 실패 ({task}): {type(e).__name__}") from None
        except anthropic.AuthenticationError:
            raise LLMError(f"llm: 인증 실패 ({task}) — API 키 확인") from None
        except anthropic.RateLimitError:
            raise LLMError(f"llm: 사용량 한도 ({task}) — 잠시 뒤 다시") from None
        except anthropic.APIStatusError as e:
            raise LLMError(f"llm: API 오류 {e.status_code} ({task}): {str(e)[:200]}") from None
        tokens = _usage(resp)
        if getattr(resp, "stop_reason", None) == "refusal":
            raise LLMError(f"llm: 답하기를 거절함 ({task})", tokens)
        if getattr(resp, "stop_reason", None) == "max_tokens":
            raise LLMError(f"llm: 답이 길이 한도에서 잘림 ({task})", tokens)
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            raise LLMError(f"llm: 답이 JSON 이 아님 ({task})", tokens) from None
        if not isinstance(data, dict):
            raise LLMError(f"llm: 답 모양이 이상함 ({task})", tokens)
        return Reply(data, *tokens)
