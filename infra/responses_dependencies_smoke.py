"""Validate installed Responses dependencies without a network request."""

from __future__ import annotations

from importlib.metadata import version


def main() -> None:
    from openai import AzureOpenAI, OpenAI

    with OpenAI(api_key="smoke-test") as client:
        if not callable(client.responses.create):
            raise RuntimeError("OpenAI Responses API unavailable")
    with AzureOpenAI(
        api_key="smoke-test",
        azure_endpoint="https://example.invalid/",
        api_version="2024-12-01-preview",
    ) as client:
        if not callable(client.responses.create):
            raise RuntimeError("Azure Responses API unavailable")
    print(f"Responses dependency smoke OK (openai={version('openai')})")


if __name__ == "__main__":
    main()
