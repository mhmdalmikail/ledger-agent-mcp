"""Structured errors for agents.

An LLM reading a stack trace may guess what went wrong and retry something harmful. Every tool error
here is a small JSON object with a stable `code`, a `retryable` flag, and a `hint` telling the agent
what to do next, so the agent's next step is decided by data, not by guessing.
"""

import json

from mcp.server.mcpserver.exceptions import ToolError

# code -> (retryable, hint for the agent)
ERROR_CATALOG: dict[str, tuple[bool, str]] = {
    "invalid_request": (False, "Fix the arguments and try again. Do not guess missing values; ask the user."),
    "account_not_found": (False, "Check the account id with the user. Never invent account ids."),
    "insufficient_funds": (False, "Tell the user the balance is too low. Do not retry or split the payment."),
    "currency_mismatch": (False, "Both accounts and the transfer must use the same currency."),
    "intent_id_reused": (False, "This intent_id was used for a different payment. Use a new intent_id."),
    "ledger_unavailable": (True, "Retry with the SAME intent_id. It is safe: the payment cannot happen twice."),
    "ledger_error": (False, "Unexpected ledger response. Report it to the user and stop."),
}


class AgentError(ToolError):
    def __init__(self, code: str, message: str):
        retryable, hint = ERROR_CATALOG[code]
        self.code = code
        payload = {"error": {"code": code, "message": message, "retryable": retryable, "hint": hint}}
        super().__init__(json.dumps(payload))
