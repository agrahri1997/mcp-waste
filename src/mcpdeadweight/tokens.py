"""Token counting for tool definitions.

Two counting modes — neither is exact for Claude models:

* **tiktoken** — uses the optional ``tiktoken`` dependency with the
  ``o200k_base`` encoding by default. ``o200k_base`` is the GPT-4o-family
  tokenizer, NOT a Claude tokenizer: absolute counts are a cross-model
  approximation. Different providers tokenize the same text differently, so
  treat all absolute numbers as estimates (the counter mode is printed on
  every report). Install with ``pip install mcp-waste[exact]``.
* **heuristic** — the built-in, dependency-free estimator (default when
  tiktoken is not importable). Linear model over the character composition
  of the payload: ASCII alphanumeric characters cost ``RUN_COST`` tokens
  each and every other non-whitespace character costs ``SYMBOL_COST``
  tokens. ``scripts/calibrate.py`` fits those two coefficients against
  tiktoken over a corpus of tool-definition payloads and reports the
  error distribution (sample size, mean, median, worst case — quoted in
  the README's Accuracy section).

Rankings, shares, byte counts, and the usage join are exact regardless of
the tokenizer; only absolute token counts are affected.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict

_ALNUM = re.compile(r"[A-Za-z0-9]+")

#: Cost per ASCII alphanumeric character (calibrated, see scripts/calibrate.py).
RUN_COST = 0.19

#: Cost per non-alphanumeric, non-whitespace character (calibrated).
SYMBOL_COST = 0.33

#: Default tiktoken encoding used in tiktoken mode.
DEFAULT_ENCODING = "o200k_base"


def tool_payload(tool: Dict[str, Any]) -> str:
    """Serialize a tool definition the way a client passes it to the model.

    Mirrors the Anthropic Messages API tool shape (``name``, ``description``,
    ``input_schema``): MCP clients convert each advertised MCP tool into
    exactly this structure when building the request the model sees.
    ``outputSchema`` and ``annotations`` are not sent to the model and are
    therefore not counted.
    """
    payload = {
        "name": tool.get("name", ""),
        "description": tool.get("description", "") or "",
        "input_schema": tool.get("inputSchema") or {},
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def heuristic_tokens(text: str) -> int:
    """Estimate the BPE token count of ``text`` without any dependency.

    Linear model: ``RUN_COST`` per alphanumeric character plus
    ``SYMBOL_COST`` per other non-whitespace character (see module docstring
    for the measured error and scripts/calibrate.py for the methodology).
    """
    if not text:
        return 0
    alnum_chars = 0
    for match in _ALNUM.finditer(text):
        alnum_chars += match.end() - match.start()
    non_space_chars = len(re.sub(r"\s+", "", text))
    symbol_chars = max(non_space_chars - alnum_chars, 0)
    estimate = RUN_COST * alnum_chars + SYMBOL_COST * symbol_chars
    return max(int(round(estimate)), 1 if text else 0)


class TokenCounter:
    """Counts tokens: tiktoken when available, else the built-in heuristic."""

    def __init__(self, prefer_tiktoken: bool = True, encoding: str = DEFAULT_ENCODING):
        self.encoding_name = encoding
        self._enc = None
        if prefer_tiktoken:
            try:
                import tiktoken  # optional extra: mcp-waste[exact]

                self._enc = tiktoken.get_encoding(encoding)
            except Exception:  # ImportError, network/model file errors, bad name
                self._enc = None

    @property
    def mode(self) -> str:
        return "tiktoken" if self._enc is not None else "heuristic"

    def mode_label(self) -> str:
        if self._enc is not None:
            return (
                "tiktoken %s (cross-model approximation — not a Claude tokenizer)"
                % self.encoding_name
            )
        return "built-in heuristic (calibrated against o200k_base; see README Accuracy)"

    def count(self, text: str) -> int:
        if self._enc is not None:
            return len(self._enc.encode(text))
        return heuristic_tokens(text)
