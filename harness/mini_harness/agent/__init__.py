"""Agent runtime public API."""

from .constants import *
from .core import Agent as Agent
from .support import (
    RunResult as RunResult,
    brief as brief,
    build_system_prompt as build_system_prompt,
    clip_tool_output as clip_tool_output,
    notice_kind as notice_kind,
)

__all__ = [
    "Agent", "RunResult", "brief", "build_system_prompt",
    "clip_tool_output", "notice_kind",
    "SOFT_STOPS", "STOP_COMPLETED", "STOP_MAX_TURNS", "STOP_LLM_ERROR",
    "STOP_DEADLINE", "STOP_STAGNATED", "STOP_TURN_CEILING",
    "STOP_EMPTY_REPLY", "STOP_LLM_TRUNCATED",
    "EMPTY_REPLY_MESSAGE", "LLM_TRUNCATED_MESSAGE",
    "STOP_TOKEN_BUDGET", "STOP_CALL_BUDGET", "CONTEXT_BUDGET",
    "TOOL_KEEP_FULL", "ARG_STUB_THRESHOLD", "STUB_PREFIX", "OMITTED_ARGS",
    "REPEAT_TOOL_MESSAGE", "DUPLICATE_RESULT_MESSAGE", "STALE_TOOL_MESSAGE",
    "MAX_CACHED_TOOL_RESULTS", "MAX_CACHED_TOOL_CHARS", "STAGNATION_LIMIT",
    "STAGNATION_STOP_MESSAGE", "TURN_CEILING", "TURN_CEILING_MESSAGE",
    "TOKEN_BUDGET_MESSAGE", "CALL_BUDGET_MESSAGE", "DEADLINE_STOP_MESSAGE",
    "TRIVIAL_SHELL_RESULT_CHARS", "OnAssistant", "OnError", "OnIteration",
    "OnToolCall", "OnToolResult", "OnToolSkip",
]

