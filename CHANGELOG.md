# Changelog

## 1.2.0 (2027-01-02)

- First real eval run: qwen3:8b on a laptop through Ollama, 31/31 scored tasks passed (1 infrastructure
  timeout). Raw output in `docs/evals/2027-01-01-qwen3-8b`.
- Fixes found by running on Windows: UTF-8 files and console, proxy bypass for local Ollama, temp-file
  cleanup that antivirus can block, per-task error isolation, nearest-rank p95.
- Expected amounts in answers match by value in any common format (fixes a scorer false negative).
- Ollama read timeout raised to 900 s (`OLLAMA_TIMEOUT_SECONDS`).

## 1.1.0 (2026-12-29)

- Run the agent and the eval suite on a free local model through Ollama: `--model ollama:<name>`.
  No API key needed; reports show local runs as free, and evals run one task at a time by default.

## 1.0.0 (2026-12-27)

- Default model is now Claude Sonnet 5.6 (`claude-sonnet-5-6`). Its signed thinking blocks are sent back
  unchanged during tool use, and `max_tokens` is 16,000 because thinking counts toward it.
- Cost estimates from published API prices: per task in `chat`, per task and in total in eval reports.

## 0.7.0 (2026-12-25): Safety

- Transfer memos are shown to the agent as flattened, length-capped text labelled untrusted.
- Tests with a fully compromised scripted agent prove the guardrails bound the damage.
- Five prompt-injection eval tasks.

## 0.6.0 (2026-12-23): Evaluation suite

- 27 outcome-scored eval tasks with reference solutions replayed in CI.
- `ledger-agent-mcp evals` with repeats, concurrency, a minimum pass rate and Markdown reports.
- Manual *Evals (Claude)* GitHub workflow.

## 0.5.0 (2026-12-20): Agent loop

- Model-agnostic agent loop bounded by turns, tool calls and repeated failures.
- Claude adapter and the `chat` command.

## 0.4.0 (2026-12-19): Reliability

- Bounded retries with jittered backoff, a deadline and `Retry-After` support.
- Circuit breaker for a ledger that stays down; chaos test with 40% injected failures.

## 0.3.0 (2026-12-15): Guardrails

- Per-transfer ceiling, rolling 24h budget, payee allowlist and human approval, stored in SQLite.
- `approvals`, `approve` and `deny` commands for humans.

## 0.2.0 (2026-12-13): Strict inputs

- `transfer` tool with per-intent idempotency keys and strict validation.
- Structured errors with codes, a retryable flag and hints.

## 0.1.0 (2026-12-09): Foundation

- MCP server with read-only `get_balance` and `list_transactions` tools, tests and CI.
