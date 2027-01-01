# Model-provider roadmap

TARS works with OpenAI-family models (OpenAI API, OpenAI-compatible endpoints,
Azure OpenAI), QwenCloud, Anthropic models and local models served through an
OpenAI-compatible Responses API. Every provider sits behind one model
boundary (`src/tars/model_provider.py`), so adding a provider does not touch the
agent loop. Phases are ordered, not dated; this is a best-effort project.

## Phase 0: OpenAI-family models (current)

Supported today through the OpenAI Python SDK: `openai/<model>` for the OpenAI
API or any OpenAI-compatible endpoint, `azure/<deployment>` for Azure OpenAI,
and `qwencloud/<model>` for QwenCloud's Responses endpoint. None of them is a
default; you name the model in `TARS_AGENTIC_MODEL`.

Remaining work:

- Keep `README.md`, `.env.example` and `tars-setup` in agreement on the
  minimum configuration.
- Publish a provider capability matrix: tool calling, streaming, structured
  output, context limits, image input, and retry behavior.
- Cover the default path in CI and smoke checks.

## Phase 1: Anthropic (available)

`anthropic/<model>` names go through `src/tars/anthropic_responses.py`, which
translates Responses requests, stream events, results, usage and errors to and
from the Messages API with the official SDK (the `anthropic` extra). Requests
are stateless: TARS sends the full input every time and never chains
responses. Prompt caching covers the instructions and the growing transcript.

Remaining work:

- Run the live smoke checks against the Anthropic API in CI; automated tests
  cover only recorded stream shapes, and live runs so far were manual.
- Replay Claude thinking blocks across tool rounds. They are dropped today,
  because the API rejects thinking blocks whose earlier history TARS edited.

## Phase 2: Local models (available)

`local/<model>` names reach a local server (Ollama, LM Studio, vLLM) through
its OpenAI-compatible Responses API. Setup, hardware and caveats are in
[Local models](local_development.md#local-models).

Remaining work:

- Small models such as `qwen3:4b` call tools correctly but often fill the typed
  terminal decision inconsistently. Find and recommend open-weight models that
  complete core coding tasks reliably.
- Add benchmark tasks for latency, tool-call correctness, context handling and
  cost, and publish recommended model profiles.

## Phase 3: Provider adapter contributions

- Document how to write a provider adapter.
- Publish provider compatibility tests that any adapter must pass.
- Note provider support changes in release notes.
- Keep proprietary SDKs in optional extras, out of the default install.

Done when a contributor can add a provider without changing core agent logic,
and each release states which providers are supported and tested.
