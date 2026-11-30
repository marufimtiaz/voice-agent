import asyncio
import time
import ollama
import json
from collections.abc import Mapping
from typing import Dict, Any, List, Optional, Callable, Awaitable

from voice_agent.services.llm_base import BaseLLMService
from voice_agent.config import settings
from voice_agent.services.tools import APPOINTMENT_TOOLS_SCHEMA
from voice_agent.services.prompts import RECEPTIONIST_SYSTEM_PROMPT

class LocalLLMService(BaseLLMService):
    def __init__(
        self,
        input_queue: asyncio.Queue,
        output_queue: asyncio.Queue,
        ui_callback: Optional[Callable[[str], Awaitable[None]]] = None
    ):
        super().__init__(
            name="LLM-Local",
            input_queue=input_queue,
            output_queue=output_queue,
            ui_callback=ui_callback
        )

        # The async client reads the stream without blocking the event loop, so audio,
        # barge-in and the websocket keep running while the model generates.
        self.client = ollama.AsyncClient(host=settings.OLLAMA_URL)
        self.set_system_prompt(RECEPTIONIST_SYSTEM_PROMPT)

    @staticmethod
    def _arguments(raw: Any) -> Dict[str, Any]:
        """Tool arguments as a dict. Ollama sends a dict and wants one back in the
        history (anything else makes every later request fail its checks)."""
        if isinstance(raw, str):
            try:
                raw = json.loads(raw) if raw.strip() else {}
            except ValueError:
                return {}
        return dict(raw) if isinstance(raw, Mapping) else {}

    def _tool_reply(self, tool: Dict[str, Any], result_json: str) -> Dict[str, Any]:
        reply = super()._tool_reply(tool, result_json)
        reply["name"] = tool["function"]["name"]
        return reply

    async def _generate_step(self, allow_tools: bool = True) -> bool:
        try:
            start_time = time.perf_counter()

            # 1. STREAMING REQUEST (Ollama has no tool_choice; omit tools to force text)
            stream = await self.client.chat(
                model=settings.OLLAMA_MODEL,
                messages=self.messages,
                tools=APPOINTMENT_TOOLS_SCHEMA if allow_tools else None,
                stream=True
            )

            full_content = ""
            buffer = ""
            tool_calls: List[Dict[str, Any]] = []

            # 2. PROCESS STREAM
            async for chunk in stream:
                # A. Collect Tools. Ollama sends each call whole, in its own chunk and
                # without an id, so each one is a new call: number them in order.
                for tc in chunk['message'].get('tool_calls') or []:
                    func = tc.get("function") or {}
                    tool_calls.append({
                        "id": f"call_{len(tool_calls)}",
                        "type": "function",
                        "function": {
                            "name": func.get("name") or "",
                            "arguments": self._arguments(func.get("arguments")),
                        },
                    })

                # B. Accumulate & Stream Content
                token = chunk['message'].get('content') or ''
                full_content += token

                # Use Shared Chunking Logic
                buffer = await self._handle_streaming_token(token, buffer)

            # Flush leftovers
            if buffer.strip():
                await self._flush_buffer(buffer)

            duration_ms = (time.perf_counter() - start_time) * 1000
            self.logger.info(f"LLM Output ({duration_ms:.1f} ms, {len(full_content)} chars)")

            # 3. UPDATE MEMORY AND EXECUTE TOOLS (If any); after tools the model answers
            # from their results, as in the cloud service.
            return await self._finish_step(full_content, tool_calls, allow_tools)

        except Exception as e:
            self.logger.error(f"LLM Error: {type(e).__name__}: {e}")
            await self._apologise()
            return False
