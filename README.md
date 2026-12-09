# Ledger Agent MCP

![CI](https://github.com/mhmdalmikail/ledger-agent-mcp/actions/workflows/ci.yml/badge.svg)

An [MCP](https://modelcontextprotocol.io) server that lets AI agents operate a payment ledger **safely**.

LLM agents retry when a tool call times out, misread instructions, and can be manipulated by text they
read. That's fine for a weather lookup and dangerous when the tool moves money. This project puts
an AI agent in front of [idempotent-ledger](https://github.com/mhmdalmikail/idempotent-ledger) and makes
it reliable through validation, guardrails, bounded retries, and an automated evaluation suite.

> **Status: work in progress.** Built in milestones; see the roadmap below.

## Roadmap

- [x] **M1: Foundation:** MCP server with read-only tools (balance, transaction history)
- [ ] **M2: Strict inputs:** typed validation, structured errors, transfer tool with per-intent idempotency keys
- [ ] **M3: Guardrails:** spending limits, account allowlist, human approval for large transfers
- [ ] **M4: Reliability:** timeouts and bounded retries, tested against a flaky ledger
- [ ] **M5: Agent loop:** CLI agent using Claude through the MCP server
- [ ] **M6: Evaluation suite:** scripted tasks with automatic scoring in CI
- [ ] **M7: Safety tests:** prompt-injection attacks (e.g. instructions hidden in transfer memos)
- [ ] **M8: Polish:** cost/latency reporting, demo, v1.0 release

## Tools (so far)

| Tool | Description |
|---|---|
| `get_balance` | Current balance of an account |
| `list_transactions` | Recent ledger entries for an account, newest first |

All tools are read-only in this milestone.

## Run it

Start the ledger (see [idempotent-ledger](https://github.com/mhmdalmikail/idempotent-ledger)):

```bash
docker compose up   # in the idempotent-ledger repo, API on :8000
```

Then install and run this server over stdio:

```bash
pip install -e .
LEDGER_URL=http://localhost:8000 ledger-agent-mcp
```

To use it from Claude Desktop or another MCP client, add it to the client's config:

```json
{
  "mcpServers": {
    "ledger": {
      "command": "ledger-agent-mcp",
      "env": { "LEDGER_URL": "http://localhost:8000" }
    }
  }
}
```

## Development

```bash
pip install -e ".[dev]"
pytest -v
ruff check .
```

Tests use a fake ledger (`httpx.MockTransport`), so no running services are needed.

## License

MIT
