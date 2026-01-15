import asyncio
import time
import ollama
import json

from voice_agent.services.llm_base import BaseLLMService
from voice_agent.config import settings
from voice_agent.services.tools import APPOINTMENT_TOOLS_SCHEMA, AppointmentToolkit

class LocalLLMService(BaseLLMService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="LLM-Local", input_queue=input_queue, output_queue=output_queue)
        
        self.set_system_prompt(
            "You are a Hospital Receptionist. "
            "Your Job: Check availability and book appointments using the provided tools. "
            "Security Rule: You MUST check the database explicitly. Do not guess. "
            "Keep answers concise and conversational (spoken English). "
            "Avoid lists or markdown formatting."
        )

    async def _generate_step(self) -> bool:
        try:
            loop = asyncio.get_running_loop()
            start_time = time.perf_counter()
            
            # 1. STREAMING REQUEST
            def run_inference():
                return ollama.chat(
                    model=settings.OLLAMA_MODEL,
                    messages=self.messages,
                    tools=APPOINTMENT_TOOLS_SCHEMA,
                    stream=True 
                )
            
            stream = await loop.run_in_executor(None, run_inference)
            
            full_content = ""
            buffer = ""
            tool_calls = []
            
            # 2. PROCESS STREAM
            for chunk in stream:
                # A. Accumulate Tools
                if chunk['message'].get('tool_calls'):
                    for tc in chunk['message']['tool_calls']:
                        tool_calls.append(tc)
                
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
            if tool_calls:
                final_message["tool_calls"] = tool_calls
            
            self.messages.append(final_message)
            duration_ms = (time.perf_counter() - start_time) * 1000
            self.logger.info(f"LLM Output ({duration_ms:.1f} ms, {len(full_content)} chars)")
            
            # 4. EXECUTE TOOLS (If any)
            if tool_calls:
                self.logger.info(f"LLM Tool Calls: {len(tool_calls)}")
                if not full_content.strip():
                     await self.output_queue.put("Let me check that for you.")
                
                for tool in tool_calls:
                    func_name = tool['function']['name']
                    args = tool['function']['arguments']
                    
                    self.logger.info(f"Tool Call: {func_name}")
                    result_json = await AppointmentToolkit.execute_tool(func_name, args)
                    
                    self.messages.append({
                        "role": "tool",
                        "content": result_json
                    })
                
                return True # Loop again!

            return False

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")
            await self.output_queue.put("I'm having trouble accessing the system.")
            return False