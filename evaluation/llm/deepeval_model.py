"""Expose our LLM clients (Gemini or Claude Code) to DeepEval as a judge model.

DeepEval metrics call `generate(prompt, schema=...)`; returning the schema
instance lets DeepEval skip its own JSON parsing. All calls go through
the client, so they get the same retries and usage tracking.
"""

from __future__ import annotations

import asyncio
from typing import Optional, Type

from deepeval.models import DeepEvalBaseLLM
from pydantic import BaseModel

class LLMDeepEvalModel(DeepEvalBaseLLM):
    def __init__(self, client):  # GeminiClient or ClaudeCodeClient
        self.client = client
        super().__init__(model=client.model)

    def load_model(self, *args, **kwargs):
        return self.client

    def generate(self, prompt: str, schema: Optional[Type[BaseModel]] = None, **kwargs):
        if schema is not None:
            return self.client.generate_json(prompt, schema)
        return self.client.generate_text(prompt)

    async def a_generate(self, prompt: str, schema: Optional[Type[BaseModel]] = None, **kwargs):
        return await asyncio.to_thread(self.generate, prompt, schema)

    def get_model_name(self, *args, **kwargs) -> str:
        return f"{self.client.provider}/{self.client.model}"

    def supports_structured_outputs(self) -> bool:
        return True

    def supports_json_mode(self) -> bool:
        return True

    def supports_log_probs(self) -> bool:
        return False
