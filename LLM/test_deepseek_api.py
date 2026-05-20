#!/usr/bin/env python3
import json
import os
import sys
import urllib.error
import urllib.request


API_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/chat/completions"
API_KEY = os.getenv("DEEPSEEK_API_KEY")
PROMPT = "你好"

TESTS = [
    ("flash_non_thinking", "deepseek-v4-flash", "disabled"),
    ("flash_thinking", "deepseek-v4-flash", "enabled"),
    ("pro_non_thinking", "deepseek-v4-pro", "disabled"),
    ("pro_thinking", "deepseek-v4-pro", "enabled"),
]


def call_deepseek(model: str, thinking: str) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "thinking": {"type": thinking},
    }
    if thinking == "enabled":
        payload["reasoning_effort"] = "high"

    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def main() -> int:
    if not API_KEY:
        print("Missing DEEPSEEK_API_KEY", file=sys.stderr)
        return 1

    ok = True
    for name, model, thinking in TESTS:
        try:
            data = call_deepseek(model, thinking)
            message = data["choices"][0]["message"]
            content = (message.get("content") or "").strip()
            reasoning = (message.get("reasoning_content") or "").strip()
            print(f"[OK] {name}: {content[:120]}")
            if thinking == "enabled":
                print(f"     reasoning returned: {bool(reasoning)}")
        except urllib.error.HTTPError as exc:
            ok = False
            body = exc.read().decode("utf-8", errors="replace")
            print(f"[FAIL] {name}: HTTP {exc.code} {body[:500]}")
        except Exception as exc:
            ok = False
            print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
