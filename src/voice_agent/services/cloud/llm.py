import asyncio
import time
from typing import List, Dict, Any, cast, Optional, Callable, Awaitable
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam, ChatCompletionToolParam

from voice_agent.services.llm_base import BaseLLMService
from voice_agent.config import settings
from voice_agent.services.prompts import DEFAULT_SYSTEM_PROMPT
from voice_agent.services.tools import APPOINTMENT_TOOLS_SCHEMA, AppointmentToolkit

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
            # default_headers=headers
        )
        
        self.set_system_prompt(DEFAULT_SYSTEM_PROMPT)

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

    async def _generate_step(self) -> bool:
        try:
            start_time = time.perf_counter()
            strict_messages = self._adapt_messages_for_model()

            stream = await self.client.chat.completions.create(
                model=settings.OPENROUTER_MODEL,
                messages=strict_messages,
                tools=cast(List[ChatCompletionToolParam], APPOINTMENT_TOOLS_SCHEMA),
                stream=True,
                extra_body={"include_usage": False}
            )
            
            full_content = ""
            buffer = ""
            tool_calls_by_id: Dict[str, Dict[str, Any]] = {}

            async for chunk in stream:
                if chunk.choices and chunk.choices[0].finish_reason == "error":
                    self.logger.error("OpenRouter Stream Error.")
                    break
                
                if not chunk.choices:
                    continue

                delta = chunk.choices[0].delta

                if delta.tool_calls:
                    for tc in delta.tool_calls:
                        call_id = tc.id or f"idx_{getattr(tc, 'index', 0)}"
                        existing = tool_calls_by_id.get(call_id)
                        if not existing:
                            existing = {
                                "id": call_id,
                                "type": "function",
                                "function": {"name": "", "arguments": ""}
                            }
                            tool_calls_by_id[call_id] = existing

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

            # Update Memory
            final_message: Dict[str, Any] = {"role": "assistant", "content": full_content}
            tool_calls = list(tool_calls_by_id.values())
            if tool_calls:
                final_message["tool_calls"] = tool_calls
            self.messages.append(final_message)
            duration_ms = (time.perf_counter() - start_time) * 1000
            self.logger.info(f"LLM Output ({duration_ms:.1f} ms, {len(full_content)} chars)")

            # Execute tools if requested
            if tool_calls:
                self.logger.info(f"LLM Tool Calls: {len(tool_calls)}")
                if not full_content.strip():
                    await self.output_queue.put("Let me check that for you.")

                for tool in tool_calls:
                    func_name = tool["function"]["name"]
                    args = tool["function"]["arguments"]

                    self.logger.info(f"Tool Call: {func_name}")
                    result_json = await AppointmentToolkit.execute_tool(func_name, args)

                    self.messages.append({
                        "role": "tool",
                        "tool_call_id": tool.get("id", ""),
                        "content": result_json
                    })

                return True

            if not full_content.strip():
                tool_context = self._get_last_tool_context()
                if tool_context:
                    tool_name, tool_result, tool_args = tool_context
                    fallback_text = self._fallback_response_from_tool(tool_name, tool_result, tool_args)
                    if fallback_text:
                        self.messages[-1]["content"] = fallback_text
                        await self._send_response(fallback_text)
            return False

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")
            return False