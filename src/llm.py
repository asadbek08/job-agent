from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx


class OpenRouterError(RuntimeError):
    pass


class OpenRouterClient:
    BASE_URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(
        self,
        api_key: str,
        model: str = "nvidia/nemotron-3-ultra-550b-a55b:free",
        fast_model: str = "nvidia/nemotron-3.5-lightning:free",
        timeout: float = 120.0,
    ):
        if not api_key:
            raise OpenRouterError(
                "OPENROUTER_API_KEY is missing. Set it in .env before running the agent."
            )
        self.api_key = api_key
        self.model = model
        self.fast_model = fast_model
        self.timeout = timeout

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        use_fast: bool = False,
        temperature: float = 0.2,
        max_tokens: int = 3500,
        retries: int = 2,
    ) -> dict[str, Any]:
        primary = self.fast_model if use_fast else self.model
        model_chain: list[str] = []
        fallback_order = (
            (
                primary,
                "nvidia/nemotron-3.5-lightning:free",
                "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
                "nvidia/nemotron-3.5-super-vl:free",
                self.model,
                "openrouter/free",
            )
            if use_fast
            else (
                primary,
                "nvidia/nemotron-3-ultra-550b-a55b:free",
                "nvidia/nemotron-3.5-super-vl:free",
                "nvidia/nemotron-3.5-lightning:free",
                "openrouter/free",
            )
        )
        for candidate in fallback_order:
            if candidate and candidate not in model_chain:
                model_chain.append(candidate)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/asadbek08/job-agent",
            "X-Title": "LinkedIn AI Job Agent",
        }

        last_err: Exception | None = None
        for model_name in model_chain:
            effort = "none" if (use_fast and "lightning" in model_name) else "low"
            payload: dict[str, Any] = {
                "model": model_name,
                "temperature": temperature,
                "max_tokens": max(max_tokens, 4096),
                "reasoning": {"effort": effort},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            for attempt in range(1, retries + 1):
                try:
                    with httpx.Client(timeout=self.timeout) as client:
                        resp = client.post(self.BASE_URL, headers=headers, json=payload)
                    if resp.status_code == 400 and "reasoning" in resp.text:
                        payload.pop("reasoning", None)
                        continue
                    if resp.status_code in (402, 404):
                        last_err = OpenRouterError(f"HTTP {resp.status_code} on {model_name}: {resp.text[:200]}")
                        break
                    if resp.status_code in (429, 500, 502, 503, 504):
                        last_err = OpenRouterError(f"HTTP {resp.status_code} on {model_name}: {resp.text[:200]}")
                        time.sleep(2.0 * attempt)
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    msg = data["choices"][0]["message"]
                    content = (msg.get("content") or "").strip()
                    if not content:
                        last_err = OpenRouterError(f"Empty content from {model_name}")
                        break
                    return _extract_json(content)
                except Exception as exc:
                    last_err = exc
                    if attempt < retries:
                        time.sleep(1.5 * attempt)

        raise OpenRouterError(f"OpenRouter request failed across {model_chain}: {last_err}")


def _extract_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        parsed = json.loads(match.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise OpenRouterError(f"Model did not return valid JSON object: {raw[:300]}")
