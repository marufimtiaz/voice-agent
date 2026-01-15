import asyncio
import time
from typing import List
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam

from voice_agent.services.llm_base import BaseLLMService
from voice_agent.config import settings

class CloudLLMService(BaseLLMService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="LLM-Cloud", input_queue=input_queue, output_queue=output_queue)
        
        # ... client setup ...
        headers = {
            "HTTP-Referer": "https://github.com/your-username/voice-agent",
            "X-Title": "Local Voice Agent"
        }
        
        self.client = AsyncOpenAI(
            base_url="https://openrouter.ai/api/v1",
            api_key=settings.OPENROUTER_API_KEY,
            default_headers=headers
        )
        
        self.set_system_prompt("You are a helpful voice assistant. Keep answers concise.")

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
                stream=True,
                extra_body={"include_usage": False}
            )
            
            full_content = ""
            buffer = ""

            async for chunk in stream:
                if chunk.choices and chunk.choices[0].finish_reason == "error":
                    self.logger.error("OpenRouter Stream Error.")
                    break
                
                if not chunk.choices or not chunk.choices[0].delta.content:
                    continue
                    
                token = chunk.choices[0].delta.content
                full_content += token
                
                # Use Shared Chunking Logic
                buffer = await self._handle_streaming_token(token, buffer)

            # Flush leftovers
            if buffer.strip():
                await self._flush_buffer(buffer)

            # Update Memory
            self.messages.append({"role": "assistant", "content": full_content})
            duration_ms = (time.perf_counter() - start_time) * 1000
            self.logger.info(f"LLM Output ({duration_ms:.1f} ms, {len(full_content)} chars)")
            
            # FUTURE: Add tool execution here if Cloud needs it
            return False

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")
            return False