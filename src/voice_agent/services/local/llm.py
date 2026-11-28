import asyncio
import time
import ollama
import json
from typing import Dict, Any, Optional, Callable, Awaitable

from voice_agent.services.llm_base import BaseLLMService
from voice_agent.config import settings
from voice_agent.services.tools import APPOINTMENT_TOOLS_SCHEMA, AppointmentToolkit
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
        
        self.set_system_prompt(RECEPTIONIST_SYSTEM_PROMPT)

    async def _generate_step(self, allow_tools: bool = True) -> bool:
        try:
            loop = asyncio.get_running_loop()
            start_time = time.perf_counter()

            # 1. STREAMING REQUEST (Ollama has no tool_choice; omit tools to force text)
            def run_inference():
                return ollama.chat(
                    model=settings.OLLAMA_MODEL,
                    messages=self.messages,
                    tools=APPOINTMENT_TOOLS_SCHEMA if allow_tools else None,
                    stream=True
                )
            
            stream = await loop.run_in_executor(None, run_inference)
            
            full_content = ""
            buffer = ""
            tool_calls_by_id: Dict[str, Dict[str, Any]] = {}
            
            # 2. PROCESS STREAM
            for chunk in stream:
                # A. Accumulate Tools
                if chunk['message'].get('tool_calls'):
                    for index, tc in enumerate(chunk['message']['tool_calls']):
                        call_id = tc.get("id") or f"idx_{index}"
                        existing = tool_calls_by_id.get(call_id)
                        if not existing:
                            existing = {
                                "id": call_id,
                                "type": "function",
                                "function": {"name": "", "arguments": ""}
                            }
                            tool_calls_by_id[call_id] = existing

                        func = tc.get("function") or {}
                        if func.get("name"):
                            existing["function"]["name"] = func.get("name")
                        if func.get("arguments"):
                            existing_args = existing["function"]["arguments"]
                            if isinstance(existing_args, dict):
                                existing["function"]["arguments"].update(func.get("arguments"))
                            elif isinstance(func.get("arguments"), dict):
                                existing["function"]["arguments"] = func.get("arguments")
                            else:
                                existing["function"]["arguments"] += func.get("arguments")
                
                # B. Accumulate & Stream Content
                token = chunk['message'].get('content', '')
                full_content += token
                
                # Use Shared Chunking Logic
                buffer = await self._handle_streaming_token(token, buffer)

            # Flush leftovers
            if buffer.strip():
                await self._flush_buffer(buffer)

            # 3. UPDATE MEMORY
            final_message = {
                "role": "assistant",
                "content": full_content
            }
            tool_calls = list(tool_calls_by_id.values())
            if tool_calls and not allow_tools:
                self.logger.warning(f"Ignoring {len(tool_calls)} tool call(s) on the final answer step.")
                tool_calls = []
            if tool_calls:
                final_message["tool_calls"] = tool_calls
            
            self.messages.append(final_message)
            duration_ms = (time.perf_counter() - start_time) * 1000
            self.logger.info(f"LLM Output ({duration_ms:.1f} ms, {len(full_content)} chars)")
            
            # 4. EXECUTE TOOLS (If any)
            if tool_calls:
                self.logger.info(f"LLM Tool Calls: {len(tool_calls)}")
                if not full_content.strip():
                    await self._ack_once()

                for tool in tool_calls:
                    func_name = tool["function"]["name"]
                    args = tool["function"]["arguments"]

                    self.logger.info(f"Tool Call: {func_name}")
                    result_json = await AppointmentToolkit.execute_tool(func_name, args)

                    self.messages.append({
                        "role": "tool",
                        "name": func_name,
                        "tool_call_id": tool.get("id", ""),
                        "content": result_json
                    })

                if not full_content.strip():
                    tool_context = self._get_last_tool_context()
                    if tool_context:
                        tool_name, tool_result, tool_args = tool_context
                        fallback_text = self._fallback_response_from_tool(tool_name, tool_result, tool_args)
                        if fallback_text:
                            self.messages[-1]["content"] = fallback_text
                            self.logger.warning(f"Speaking: {fallback_text}")
                            await self._send_response(fallback_text)
                            return False

                return True # Loop again!

            if not full_content.strip():
                tool_context = self._get_last_tool_context()
                if tool_context:
                    tool_name, tool_result, tool_args = tool_context
                    fallback_text = self._fallback_response_from_tool(tool_name, tool_result, tool_args)
                    if fallback_text:
                        self.messages[-1]["content"] = fallback_text
                        self.logger.warning(f"Speaking: {fallback_text}")
                        await self._send_response(fallback_text)

            return False

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")
            error_text = "I'm having trouble accessing the system."
            self.messages.append({"role": "assistant", "content": error_text})
            await self._send_response(error_text)
            return False