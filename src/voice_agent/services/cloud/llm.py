import asyncio
import time
from typing import List, Dict, Any, cast, Optional, Callable, Awaitable
import httpx
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam

from voice_agent.services.llm_base import BaseLLMService
from voice_agent.config import settings
from voice_agent.services.prompts import RECEPTIONIST_SYSTEM_PROMPT
from voice_agent.services.tools import APPOINTMENT_TOOLS_SCHEMA

class CloudLLMService(BaseLLMService):
    def __init__(
        self, 
        input_queue: asyncio.Queue, 
        output_queue: asyncio.Queue,
        ui_callback: Optional[Callable[[str], Awaitable[None]]] = None
    ):
        super().__init__(
            name="LLM-Cloud", 
            input_queue=input_queue, 
            output_queue=output_queue,
            ui_callback=ui_callback
        )
        
        # # ... client setup ...
        # headers = {
        #     "HTTP-Referer": "https://github.com/your-username/voice-agent",
        #     "X-Title": "Local Voice Agent"
        # }
        
        self.client = AsyncOpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=settings.OPENROUTER_API_KEY,
            # A stalled request would hold up every later turn; fail fast and apologise.
            timeout=httpx.Timeout(settings.LLM_READ_TIMEOUT_SECONDS,
                                  connect=settings.LLM_CONNECT_TIMEOUT_SECONDS),
            max_retries=settings.LLM_MAX_RETRIES,
            # default_headers=headers
        )
        
        self.set_system_prompt(RECEPTIONIST_SYSTEM_PROMPT)

    def _adapt_messages_for_model(self) -> List[ChatCompletionMessageParam]:
        """Adapt system messages for providers/models that don't support system/developer instructions."""
        # Some OpenRouter providers (e.g., Google Gemini/Gemma) reject system/developer roles.
        if settings.OPENROUTER_MODEL.startswith("google/"):
            adapted: List[ChatCompletionMessageParam] = []
            for i, msg in enumerate(self.messages):
                if i == 0 and msg.get("role") == "system":
                    adapted.append({
                        "role": "user",
                        "content": f"[System Instruction]\n{msg.get('content', '')}"  # type: ignore
                    })
                else:
                    adapted.append(msg)  # type: ignore
            return adapted
        return self.messages  # type: ignore

    async def _generate_step(self, allow_tools: bool = True) -> bool:
        try:
            start_time = time.perf_counter()
            strict_messages = self._adapt_messages_for_model()

            stream = await self.client.chat.completions.create(
                model=settings.OPENROUTER_MODEL,
                messages=strict_messages,
                tools=cast(List[ChatCompletionToolParam], APPOINTMENT_TOOLS_SCHEMA),
                # Tools stay declared (the history contains tool calls) but can't be called.
                tool_choice="auto" if allow_tools else "none",
                stream=True,
                extra_body={"include_usage": False}
            )
            
            full_content = ""
            buffer = ""
            # Keyed by stream index: only a call's first chunk carries its id.
            tool_calls_by_index: Dict[int, Dict[str, Any]] = {}

            async for chunk in stream:
                if chunk.choices and chunk.choices[0].finish_reason == "error":
                    # Whatever came before is half a reply; apologise instead (below).
                    raise RuntimeError("OpenRouter stream ended with an error")

                if not chunk.choices:
                    continue

                delta = chunk.choices[0].delta

                if delta.tool_calls:
                    for tc in delta.tool_calls:
                        index = tc.index or 0
                        existing = tool_calls_by_index.get(index)
                        if not existing:
                            existing = {
                                "id": tc.id or f"call_{index}",
                                "type": "function",
                                "function": {"name": "", "arguments": ""}
                            }
                            tool_calls_by_index[index] = existing
                        elif tc.id:
                            existing["id"] = tc.id

                        if tc.function and tc.function.name:
                            existing["function"]["name"] = tc.function.name
                        if tc.function and tc.function.arguments:
                            existing["function"]["arguments"] += tc.function.arguments

                if delta.content:
                    token = delta.content
                    full_content += token

                    # Use Shared Chunking Logic
                    buffer = await self._handle_streaming_token(token, buffer)

            # Flush leftovers
            if buffer.strip():
                await self._flush_buffer(buffer)

            duration_ms = (time.perf_counter() - start_time) * 1000
            self.logger.info(f"LLM Output ({duration_ms:.1f} ms, {len(full_content)} chars)")

            # Update memory and run any tools requested
            tool_calls = [tool_calls_by_index[i] for i in sorted(tool_calls_by_index)]
            return await self._finish_step(full_content, tool_calls, allow_tools)

        except Exception as e:
            self.logger.error(f"LLM Error: {type(e).__name__}: {e}")
            await self._apologise()
            return False