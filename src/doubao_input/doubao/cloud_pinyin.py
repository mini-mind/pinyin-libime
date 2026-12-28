"""Cloud pinyin -> Chinese sentence conversion via Doubao's web chat API.

WP3: uses the SAME credentials captured by the login/ASR flow
(ParamsStore / ASRParams: full cookie jar + device_id + web_id) to call
Doubao's web chat-completion endpoint and ask the model to convert a raw
pinyin string into the most likely Chinese sentence.

Endpoint research (done 2026-12, no live request was spent; sources are
community reverse-engineering projects that hit the exact endpoint):

- POST https://www.doubao.com/samantha/chat/completion
  Query params follow the samantha-web family (aid=497858, samantha_web=1,
  version_code=20800, device_id / web_id / tea_uuid / web_tab_id, ...) -
  same family as this project's FIXED_QUERY_PARAMS used for the ASR WSS
  (src/doubao_input/doubao/config.py).

- Source 1 (original): LLM-Red-Team/doubao-free-api, src/api/controllers/chat.ts
  (GitHub repo taken down; Gitee mirror: gitee.com/llm-red-team/doubao-free-api).
  Authenticates with a cookie built ONLY from the session token:
  `Cookie: sessionid=<token>; sessionid_ss=<token>`, browser-like
  Origin/Referer (https://www.doubao.com) headers, and it *fakes*
  msToken (96 random base64url bytes) and a_bogus ("mf-<34 rand>-<6 rand>")
  as query params - i.e. the server does NOT validate a real signature for
  this endpoint.

- Source 2 (2025 maintained fork): kettly1260/doubao-free-api (fork of
  1994qrq/2025doubao-free-api), src/api/controllers/chat.ts. Same endpoint,
  cookie-only auth. It defines generateFakeMsToken()/generateFakeABogus()
  but never calls them on the chat-completion path. Request body:

      {
        "messages": [{"content": "{\\"text\\": "<prompt>"}",   # JSON string
                      "content_type": 2001,
                      "attachments": [], "references": []}],
        "completion_option": {is_regen: false, with_suggest: true,
            need_create_conversation: true, launch_stage: 1, ...},
        "evaluate_option": {"web_ab_params": ""},
        "section_id": "26<16 random digits>",
        "conversation_id": "0",
        "local_conversation_id": "local_16<14 random digits>",
        "local_message_id": "<uuid>"
      }

- SSE response (both sources parse it identically): content-type
  text/event-stream; the SSE event NAME is irrelevant - dispatch on the
  JSON in each `data:` payload:
      {"code": 0,                      # non-zero -> error (+ "message")
       "event_type": 2001,             # 2001 = content chunk, 2003 = end
       "event_data": "<json string>"}  # nested JSON, re-parsed
  event_data -> {conversation_id, is_finish, message: {content, content_type}};
  message.content is itself a JSON string whose {"delta": {"text": "..."}} /
  {"text": "..."} / plain string carries the incremental text.

Risk control: with only sessionid-style cookies both projects pass, and
fake msToken/a_bogus are accepted, so no real signature is required as of
the research date. This client sends the FULL captured cookie jar (which
normally includes a real msToken from the login session), which is
strictly stronger than what the reference projects use. If ByteDance
tightens risk control (4xx / code-in-body / non-SSE responses), this
module must fail closed (return None) - it does.

TODO(fallback): if direct web access becomes unusable, switch to the
official Volcengine Ark API (火山方舟, doubao-seed models) - requires an
API key, which breaks the "reuse login credentials" property; not
implemented here on purpose.

Design:
- stdlib only: http.client + json + threading (+ gi GLib for the async
  callback marshalling). No new pip dependencies.
- convert() is synchronous and NEVER raises; any failure (network, auth,
  risk control, timeout, empty result) logs and returns None.
- convert_async() runs convert() on a daemon thread and marshals the
  callback onto the GTK main thread via GLib.idle_add (thread-safe from
  worker threads).
- `timeout` is the TOTAL budget for one convert() call (connect + first
  byte + full SSE drain). A failed attempt is retried at most once (0.5s
  backoff) and only if budget remains; soft failures (HTTP error status,
  API error code, empty body) are NOT retried to avoid poking risk
  control more than necessary.
"""

from __future__ import annotations

import http.client
import json
import logging
import random
import threading
import time
import uuid
from http import HTTPStatus
from urllib.parse import urlencode

from doubao_input.doubao.config import FIXED_QUERY_PARAMS, ORIGIN, WEBVIEW_USER_AGENT
from doubao_input.doubao.params_store import ASRParams

logger = logging.getLogger(__name__)

CHAT_COMPLETION_PATH = "/samantha/chat/completion"

# User-message template. The "output the result only" constraint is the
# load-bearing part - any explanation/quote in the reply would be typed
# into the user's document.
PROMPT_TEMPLATE = (
    "将下面的拼音串转换为最可能的中文句子,只输出转换结果本身,"
    "不要解释、不要引号:\n{pinyin}"
)

_RETRY_BACKOFF_SECONDS = 0.5
_MAX_ATTEMPTS = 2  # initial attempt + at most 1 retry (network errors only)
_READ_CHUNK = 8192
_BODY_SNIPPET_BYTES = 512  # diagnostic body prefix kept in logs

# Doubao samantha SSE event types (see module docstring).
_EVENT_CHUNK = 2001
_EVENT_END = 2003


class CloudPinyinClient:
    """Convert pinyin strings to Chinese sentences via Doubao's web chat API."""

    def __init__(self, params: ASRParams, timeout: float = 4.0) -> None:
        self._params = params
        self._timeout = timeout

    # ------------------------------------------------------------------
    # Public API (frozen interface)
    # ------------------------------------------------------------------

    def convert(self, pinyin: str) -> str | None:
        """Synchronously convert `pinyin` to a Chinese sentence.

        Returns the stripped reply text, or None on ANY failure.
        Never raises.
        """
        pinyin = (pinyin or "").strip()
        if not pinyin:
            logger.warning("Cloud pinyin convert called with empty input")
            return None

        deadline = time.monotonic() + self._timeout
        prompt = PROMPT_TEMPLATE.format(pinyin=pinyin)

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                logger.warning(
                    "Cloud pinyin convert out of budget before attempt %d", attempt
                )
                return None
            try:
                # Soft failures (HTTP status, API error code, empty reply)
                # return None directly - no retry, do not poke risk control.
                return self._request_once(prompt, remaining)
            except Exception as e:  # network-level failure -> maybe retry
                logger.warning(
                    "Cloud pinyin attempt %d/%d failed: %s: %s",
                    attempt, _MAX_ATTEMPTS, type(e).__name__, e,
                )
                if attempt >= _MAX_ATTEMPTS:
                    return None
                backoff = min(_RETRY_BACKOFF_SECONDS, deadline - time.monotonic())
                if backoff <= 0:
                    return None
                time.sleep(backoff)
        return None  # unreachable, keeps type-checkers happy

    def convert_async(self, pinyin: str, callback) -> None:
        """Convert on a background thread; callback(result) fires later.

        The callback is marshalled onto the GTK main thread via
        GLib.idle_add (safe to call from any thread). Returns immediately.
        """
        glib = _load_glib()

        def _worker() -> None:
            result = self.convert(pinyin)
            if glib is not None:
                glib.idle_add(_invoke_callback, callback, result)
            else:
                logger.warning(
                    "GLib unavailable; invoking cloud-pinyin callback on worker thread"
                )
                _invoke_callback(callback, result)

        threading.Thread(target=_worker, name="cloud-pinyin", daemon=True).start()

    # ------------------------------------------------------------------
    # HTTP / SSE
    # ------------------------------------------------------------------

    def _request_once(self, prompt: str, budget: float) -> str | None:
        """One full request+stream cycle. Raises on network errors.

        Returns None (logs the reason) for soft failures: non-200 status,
        non-SSE content type, API error code, or empty reply.
        """
        headers, body = self._build_request(prompt)
        conn = http.client.HTTPSConnection(
            ORIGIN.split("://", 1)[1], timeout=max(budget, 0.1)
        )
        try:
            # Body must be bytes: http.client encodes str bodies as
            # latin-1, which explodes on the Chinese prompt text.
            conn.request(
                "POST", headers.pop("_path"), body=body.encode("utf-8"),
                headers=headers,
            )
            resp = conn.getresponse()

            status = resp.status
            content_type = resp.getheader("Content-Type", "")
            if status != HTTPStatus.OK or "text/event-stream" not in content_type:
                snippet = resp.read(_BODY_SNIPPET_BYTES).decode("utf-8", "replace")
                logger.warning(
                    "Cloud pinyin request rejected: status=%d content-type=%s body=%r",
                    status, content_type or "?", snippet,
                )
                return None

            return self._drain_stream(resp, budget)
        finally:
            conn.close()

    def _drain_stream(self, resp: http.client.HTTPResponse, budget: float) -> str | None:
        """Read the SSE stream until the end event; return joined text.

        Raises socket-level exceptions on timeout/connection problems so
        the caller can apply its retry policy.
        """
        deadline = time.monotonic() + budget
        parts: list[str] = []
        data_lines: list[str] = []
        finished = False
        errored = False

        def _dispatch() -> None:
            nonlocal finished, errored
            payload = "\n".join(data_lines)
            data_lines.clear()
            if not payload or finished or errored:
                return
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                logger.debug("Cloud pinyin: non-JSON SSE payload %r", payload[:120])
                return
            if not isinstance(obj, dict):
                return
            code = obj.get("code", 0)
            if code:
                logger.warning(
                    "Cloud pinyin API error: code=%s message=%s",
                    code, obj.get("message", ""),
                )
                errored = True
                return
            event_type = obj.get("event_type")
            if event_type == _EVENT_END:
                finished = True
                return
            if event_type != _EVENT_CHUNK:
                return
            text = _extract_chunk_text(obj.get("event_data"))
            if text:
                parts.append(text)

        # read1() returns whatever the current chunked-transfer block holds
        # without waiting to fill the buffer (verified against a chunked
        # SSE source); plain read(amt) would block until 8192 bytes pile up.
        read_chunk = getattr(resp, "read1", None) or resp.read
        buf = b""

        while not finished and not errored:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning(
                    "Cloud pinyin stream timeout after %.2fs (got %d chars)",
                    budget, sum(len(p) for p in parts),
                )
                return None
            chunk = read_chunk(_READ_CHUNK)
            if not chunk:
                break  # server closed the stream
            # Feed complete lines only; keep partial (possibly mid-UTF-8)
            # bytes in the buffer for the next round.
            buf += chunk
            while b"\n" in buf and not finished and not errored:
                raw_line, buf = buf.split(b"\n", 1)
                line = raw_line.rstrip(b"\r").decode("utf-8")
                if line == "":
                    _dispatch()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip(" "))
                # event:/id:/retry:/":"-comments: irrelevant, skip.

        # Flush a trailing event that lacked its blank-line terminator.
        if data_lines and not finished and not errored:
            _dispatch()

        if errored:
            return None
        text = _strip_wrapping_quotes("".join(parts).strip())
        if not text:
            logger.warning("Cloud pinyin stream ended with empty reply")
            return None
        return text

    def _build_request(self, prompt: str) -> tuple[dict[str, str], str]:
        """Build POST path+headers and JSON body (UTF-8 str) per the
        researched shape."""
        # Query params: samantha-web family, same base as the ASR WSS URL
        # (config.FIXED_QUERY_PARAMS), minus ASR-only "format", plus the
        # ids. region/sys_region="CN" per the reference implementations
        # (config leaves them empty for the WSS path).
        query = {k: v for k, v in FIXED_QUERY_PARAMS.items() if k != "format"}
        query.update(
            {
                "region": "CN",
                "sys_region": "CN",
                "device_id": self._params.device_id,
                "web_id": self._params.web_id,
                "tea_uuid": self._params.web_id,
                "web_tab_id": str(uuid.uuid4()),
            }
        )
        path = f"{CHAT_COMPLETION_PATH}?{urlencode(query)}"

        message = {
            "content": json.dumps({"text": prompt}, ensure_ascii=False),
            "content_type": 2001,
            "attachments": [],
            "references": [],
        }
        body = json.dumps(
            {
                "messages": [message],
                "completion_option": {
                    "is_regen": False,
                    "with_suggest": True,
                    "need_create_conversation": True,
                    "launch_stage": 1,
                    "is_replace": False,
                    "is_delete": False,
                    "message_from": 0,
                    "action_bar_skill_id": 0,
                    "use_deep_think": False,
                    "use_auto_cot": False,
                    "resend_for_regen": False,
                    "enable_commerce_credit": False,
                    "event_id": "0",
                },
                "evaluate_option": {"web_ab_params": ""},
                "section_id": _random_prefixed_number("26", 16),
                "conversation_id": "0",
                "local_conversation_id": _random_prefixed_number("local_16", 14),
                "local_message_id": str(uuid.uuid4()),
            },
            ensure_ascii=False,
        )

        headers = {
            # "_path" is consumed in _request_once (http.client wants the
            # path on the request() call, not among headers).
            "_path": path,
            "Cookie": self._params.cookie_header,
            "Content-Type": "application/json",
            "Accept": "text/event-stream, */*",
            "Origin": ORIGIN,
            "Referer": f"{ORIGIN}/chat/",
            "User-Agent": WEBVIEW_USER_AGENT,
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            "X-Flow-Trace": f"04-{uuid.uuid4().hex}-{uuid.uuid4().hex[:16]}-01",
            "agw-js-conv": "str, str",
        }
        return headers, body


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


def _extract_chunk_text(event_data) -> str:
    """Pull the incremental text out of a 2001 event's event_data field.

    event_data is a JSON *string* -> dict with message.content, where
    content is again a JSON string / {"delta": {"text"}} / {"text"} /
    plain string (per the reference parsers).
    """
    try:
        result = (
            json.loads(event_data) if isinstance(event_data, str) else event_data
        )
    except json.JSONDecodeError:
        return ""
    if not isinstance(result, dict):
        return ""
    if result.get("is_finish"):
        return ""  # terminator handled by the stream loop via event_type/end
    message = result.get("message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError:
            return content  # plain text reply
        return _text_from_parsed(parsed)
    return _text_from_parsed(content)


def _text_from_parsed(parsed) -> str:
    """Extract text from a parsed message.content value."""
    if isinstance(parsed, str):
        return parsed
    if not isinstance(parsed, dict):
        return ""
    delta = parsed.get("delta")
    if isinstance(delta, dict) and isinstance(delta.get("text"), str):
        return delta["text"]
    if isinstance(parsed.get("text"), str):
        return parsed["text"]
    if isinstance(parsed.get("content"), str):
        return parsed["content"]
    return ""  # non-text payloads (images, search cards, ...)


_QUOTE_PAIRS = (
    ("\u201c", "\u201d"),  # “ ”
    ("\u300c", "\u300d"),  # 「 」
    ("\u300e", "\u300f"),  # 『 』
    ("\u2018", "\u2019"),  # ‘ ’
    ('"', '"'),
    ("'", "'"),
)


def _strip_wrapping_quotes(text: str) -> str:
    """Remove symmetric quote pairs the model may wrap the answer in."""
    for _ in range(3):  # tolerate nested wrapping
        stripped = text.strip()
        if len(stripped) < 2:
            return stripped
        for left, right in _QUOTE_PAIRS:
            if stripped.startswith(left) and stripped.endswith(right):
                text = stripped[1:-1]
                break
        else:
            return stripped
    return text.strip()


def _random_prefixed_number(prefix: str, digits: int) -> str:
    return prefix + "".join(random.choice("0123456789") for _ in range(digits))


def _load_glib():
    """Import GLib lazily; returns None when gi is unavailable."""
    try:
        import gi

        gi.require_version("GLib", "2.0")
        from gi.repository import GLib

        return GLib
    except Exception as e:  # pragma: no cover - depends on deployment
        logger.debug("GLib import failed: %s", e)
        return None


def _invoke_callback(callback, result) -> bool:
    """Run `callback(result)` inside a GLib idle handler; never raises."""
    try:
        callback(result)
    except Exception:
        logger.exception("Cloud pinyin callback raised")
    return False  # do not repeat the idle source
