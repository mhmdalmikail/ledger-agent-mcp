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
    "ledger_circuit_open": (True, "The ledger is down. Wait retry_after_seconds before retrying with the SAME "
                                  "intent_id, and tell the user the payment is delayed, not failed."),
    "ledger_error": (False, "Unexpected ledger response. Report it to the user and stop."),
    # Guardrails
    "limit_exceeded": (False, "This amount is above the per-transfer limit. Tell the user; do not split it up."),
    "daily_limit_exceeded": (False, "The 24-hour spending limit would be exceeded. Tell the user and stop."),
    "payee_not_allowed": (False, "This account is not an approved payee. Only a human can add payees."),
    "approval_required": (False, "A human must approve this transfer. Tell the user the approval_id. After they "
                                 "approve, call transfer again with the SAME intent_id and the same details. "
                                 "Do not lower or split the amount to avoid approval."),
    "approval_denied": (False, "A human denied this transfer. Do not retry it. Tell the user."),
}


class AgentError(ToolError):
    def __init__(self, code: str, message: str, **details):
        retryable, hint = ERROR_CATALOG[code]
        self.code = code
        payload = {"error": {"code": code, "message": message, "retryable": retryable, "hint": hint, **details}}
        super().__init__(json.dumps(payload))
