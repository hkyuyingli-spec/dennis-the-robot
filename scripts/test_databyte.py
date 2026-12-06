"""Manually measure Databyte streaming latency without displaying credentials."""

import os
import time

from openai import OpenAI

from backend.providers import DEFAULT_DATABYTE_BASE_URL, DEFAULT_DATABYTE_MODEL


def main() -> None:
    api_key = os.getenv("DATABYTE_API_KEY")
    base_url = (os.getenv("DATABYTE_BASE_URL") or "").strip() or DEFAULT_DATABYTE_BASE_URL
    model = (os.getenv("DATABYTE_MODEL") or "").strip() or DEFAULT_DATABYTE_MODEL
    if not api_key:
        raise SystemExit("Set DATABYTE_API_KEY.")

    client = OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=30,
        max_retries=0,
    )
    started = time.monotonic()
    first_token = None
    try:
        stream = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Reply with a short greeting."}],
            stream=True,
        )
        for chunk in stream:
            choices = getattr(chunk, "choices", ())
            if (
                first_token is None
                and choices
                and getattr(choices[0].delta, "content", None)
            ):
                first_token = time.monotonic()
        latency_ms = (time.monotonic() - started) * 1000
        ttft = (
            f"{(first_token - started) * 1000:.0f}"
            if first_token is not None
            else "unavailable"
        )
    except Exception:
        raise SystemExit(
            "Databyte request failed; check configuration and provider availability."
        ) from None
    finally:
        client.close()

    print(
        f"provider=databyte model={model} latency_ms={latency_ms:.0f} "
        f"ttft_ms={ttft}"
    )


if __name__ == "__main__":
    main()
