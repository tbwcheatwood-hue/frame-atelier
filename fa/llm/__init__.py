"""Local LM Studio text engine: prompts, client and background worker."""

from fa.contracts import LLMConfig, LLMResponse

from .lmstudio import LLMCancelled, LLMError, LMStudioClient
from .prompts import (TITLE_STYLES, WORKFLOWS, build_messages, enhancer_messages,
                      parse_enhanced, parse_response, repo_query_messages,
                      scene_messages, summarize_project, system_prompt,
                      title_messages)
from .worker import LLMWorker, TextJob

__all__ = [
    "LLMConfig", "LLMResponse", "LLMError", "LLMCancelled", "LMStudioClient",
    "LLMWorker", "TextJob", "TITLE_STYLES", "WORKFLOWS", "build_messages",
    "system_prompt", "parse_response", "parse_enhanced", "summarize_project",
    "enhancer_messages", "title_messages", "scene_messages",
    "repo_query_messages",
]
