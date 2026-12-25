"""Tool-calling layer for the Groq chat completions API."""

from toolcall.config import Settings
from toolcall.errors import ToolError
from toolcall.executor import ToolOutcome, execute_tool_calls
from toolcall.loop import ConversationResult, run_conversation
from toolcall.registry import ToolRegistry
from toolcall.schema import ToolSpec, function_to_tool

__all__ = [
    "ConversationResult",
    "Settings",
    "ToolError",
    "ToolOutcome",
    "ToolRegistry",
    "ToolSpec",
    "execute_tool_calls",
    "function_to_tool",
    "run_conversation",
]
