"""Staging-only Ollama streaming adapter.

This adapter generates draft speech, not approved prices or tool actions.
Keep the Ollama server on loopback; a remote deployment needs an authenticated
private transport. Local endpoint does not itself prove local model execution.
"""
import json
from .conversation_context import ConversationWindow, clean_text
from urllib.parse import urlsplit

import aiohttp

from .streaming_contracts import SpokenDelta
from .provider_contract import OLLAMA, http_failure, provider_boundary


class OllamaStreamingLLM:
    capabilities = OLLAMA

    def __init__(self, model, system_prompt, base_url="http://127.0.0.1:11434",
                 max_tokens=160, timeout_s=30.0, usage=None, history=None, safe_speech=False):
        url = urlsplit(base_url)
        if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username or url.password or url.path not in ("", "/")
                or url.query or url.fragment):
            raise ValueError("Ollama staging endpoint must be loopback HTTP")
        if not isinstance(model, str) or not model.strip():
            raise ValueError("explicit model required")
        if not isinstance(max_tokens, int) or not 1 <= max_tokens <= 512:
            raise ValueError("invalid generation limit")
        if not 0 < timeout_s <= 120:
            raise ValueError("invalid generation timeout")
        self.endpoint = base_url.rstrip("/") + "/api/chat"
        self.model = model
        self.system_prompt = system_prompt
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self.usage = usage
        self.history = history if history is not None else ConversationWindow()
        self.last_generation_reason = None
        self.safe_speech = safe_speech

    async def generate(self, transcript):
        if not isinstance(transcript, str) or not transcript.strip() or len(transcript) > 4000:
            raise ValueError("invalid transcript")
        transcript = clean_text(transcript)
        self.last_generation_reason = None
        if not transcript:
            self.last_generation_reason = "empty_input"
            yield SpokenDelta("Уточните, пожалуйста, ваш вопрос.")
            return
        parts = []
        chars = events = 0
        pending = ""
        payload = {
            "model": self.model,
            "messages": self.history.messages(self.system_prompt, transcript),
            "stream": True,
            "think": False,
            "options": {"num_predict": self.max_tokens},
            "keep_alive": "5m",
        }
        operation = self.usage.begin("ollama_llm") if self.usage is not None else None
        timeout = aiohttp.ClientTimeout(total=self.timeout_s, connect=3, sock_read=10)
        with provider_boundary("ollama"):
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
                async with session.post(self.endpoint, json=payload, allow_redirects=False) as response:
                    if response.status != 200:
                        raise http_failure("ollama", response.status, "ollama")
                    async for raw in response.content:
                        events += 1
                        if events > 512:
                            self.last_generation_reason = 'generation_limit'
                            yield SpokenDelta(' Не могу продолжить ответ. Требуется уточнение.')
                            return
                        if not raw.strip():
                            continue
                        if len(raw) > 65536:
                            raise ValueError("ollama_response_line_too_large")
                        event = json.loads(raw)
                        if not isinstance(event, dict) or event.get("error"):
                            raise ConnectionError("ollama_provider_error")
                        message = event.get("message", {})
                        if not isinstance(message, dict):
                            raise ValueError("invalid ollama message")
                        if message.get("tool_calls"):
                            raise ValueError("unexpected tool call in speech stream")
                        text = message.get("content", "")
                        if not isinstance(text, str):
                            raise ValueError("invalid ollama content")
                        # message.thinking is never forwarded to the speech path.
                        done = event.get("done") is True
                        if operation is not None:
                            if text:
                                operation.add("output_characters", len(text))
                            if done:
                                for source, target in (("prompt_eval_count", "input_tokens"), ("eval_count", "output_tokens")):
                                    value = event.get(source)
                                    if type(value) is int and value >= 0:
                                        operation.set(target, value)
                                operation.finish()
                        # Hold incomplete bracket tokens across NDJSON deltas.
                        pending += text
                        if not done and (pending.rfind("[") > pending.rfind("]") or pending.rfind("<") > pending.rfind(">")):
                            cut = max(pending.rfind("[") if pending.rfind("[") > pending.rfind("]") else -1,
                                      pending.rfind("<") if pending.rfind("<") > pending.rfind(">") else -1)
                            ready, pending = pending[:cut], pending[cut:]
                        else:
                            ready, pending = pending, ""
                        chars += len(text)
                        if chars > 3600 or (done and type(event.get("eval_count")) is int
                                             and event["eval_count"] > self.max_tokens):
                            self.last_generation_reason = "generation_limit"
                            yield SpokenDelta(" Не могу продолжить ответ. Требуется уточнение.")
                            return
                        # Preserve whitespace in valid streaming deltas.
                        if ready:
                            from .conversation_context import TAG, ROLE_MARKER
                            spoken = ROLE_MARKER.sub(" ", TAG.sub(" ", ready))
                            if spoken.strip():
                                parts.append(spoken)
                                if not self.safe_speech:
                                    yield SpokenDelta(spoken)
                        if done:
                            if not "".join(parts).strip():
                                self.last_generation_reason = "empty_response"
                                yield SpokenDelta("Не удалось получить ответ. Требуется уточнение.")
                                return
                            self.last_generation_reason = "complete"
                            answer = "".join(parts)
                            if self.safe_speech:
                                from .conversation_context import safe_draft
                                answer = safe_draft(answer)
                                yield SpokenDelta(answer)
                            self.history.remember(transcript, answer)
                            return
                    raise ConnectionError("ollama_incomplete_stream")
