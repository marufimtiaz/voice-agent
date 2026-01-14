import asyncio
import re  # <--- NEW IMPORT
from openai import AsyncOpenAI, APIError
from openai.types.chat import ChatCompletionMessageParam

from voice_agent.services.base import BaseService
from voice_agent.config import settings

class CloudLLMService(BaseService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="LLM-Cloud")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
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
        
        self.messages: list[ChatCompletionMessageParam] = [
            {
                "role": "system", 
                "content": "You are a helpful voice assistant. Keep answers concise."
            }
        ]

    async def process(self):
        while self.is_running:
            text = await self.input_queue.get()
            self.messages.append({"role": "user", "content": text})
            await self._generate_and_stream()
            self.input_queue.task_done()

    async def _generate_and_stream(self):
        try:
            stream = await self.client.chat.completions.create(
                model=settings.OPENROUTER_MODEL,
                messages=self.messages,
                stream=True,
                extra_body={"include_usage": False}
            )
            
            buffer = ""
            full_response = ""

            async for chunk in stream:
                if chunk.choices and chunk.choices[0].finish_reason == "error":
                    self.logger.error("OpenRouter Stream Error.")
                    break
                
                if not chunk.choices or not chunk.choices[0].delta.content:
                    continue
                    
                token = chunk.choices[0].delta.content
                buffer += token
                full_response += token
                
                # --- HYBRID CHUNKING STRATEGY ---
                
                # 1. PRIORITY: Full Sentences (Regex)
                # Look for [.!?] followed by space or end of string
                # This handles "Dr.", "Mr." correctly if you tune the regex, 
                # but simple [.!?] is usually fine for voice.
                parts = re.split(r'(?<=[.!?])\s+', buffer)
                
                if len(parts) > 1:
                    for sentence in parts[:-1]:
                        if sentence.strip():
                            await self._flush_buffer(sentence)
                    buffer = parts[-1] # Keep the incomplete remainder
                    continue # Skip the comma check if we just flushed a sentence

                # 2. SECONDARY: Long Pause Splitting (Commas)
                # Only split on comma if the buffer is "long enough" (> 30 chars)
                # This prevents chopping up "No, thanks" but splits long lectures.
                if len(buffer) > 20 and token in [",", ":", ";", "—"]:
                    # Find the last punctuation index to be safe
                    # (We simply flush the whole buffer because the token IS the punctuation)
                    await self._flush_buffer(buffer)
                    buffer = ""

            # Flush leftovers
            if buffer.strip():
                await self._flush_buffer(buffer)

            self.messages.append({"role": "assistant", "content": full_response})

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")

    async def _flush_buffer(self, text: str):
        # Clean up newlines that might be stuck to the text
        clean_text = text.strip().replace("*", "").replace("\n", " ")
        if len(clean_text) > 1:
            self.logger.info(f"Thinking (Cloud): {clean_text}")
            await self.output_queue.put(clean_text)