import asyncio
import ollama
import re

from voice_agent.services.base import BaseService
from voice_agent.config import settings

class LocalLLMService(BaseService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="LLM")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
        # Optimized System Prompt for Voice
        # We tell it to use short sentences to reduce TTS latency.
        self.messages = [
            {
                "role": "system", 
                "content": (
                    "You are a helpful voice assistant. "
                    "Keep answers concise and conversational. "
                    "Use short sentences where possible. "
                    "Avoid markdown like **bold** or # headings."
                )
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
            loop = asyncio.get_running_loop()
            
            def run_inference():
                return ollama.chat(
                    model=settings.OLLAMA_MODEL,
                    messages=self.messages,
                    stream=True
                )

            stream = await loop.run_in_executor(None, run_inference)
            
            buffer = ""
            full_response = ""

            for chunk in stream:
                token = chunk['message']['content']
                buffer += token
                full_response += token
                
                # --- SMART CHUNKING LOGIC ---
                
                # 1. Check for sentence endings (Strong Pause)
                if token in [".", "?", "!", "\n"]:
                    await self._flush_buffer(buffer)
                    buffer = ""
                    continue

                # 2. Check for "Fast Acks" (Instant Feedback)
                # If the buffer is just "Sure", "Okay", "Yes" -> Send immediately
                clean_buffer = buffer.strip().lower()
                if clean_buffer in ["sure", "okay", "yes", "absolutely", "correct"]:
                    # We append a period to ensure TTS treats it as a full statement
                    await self._flush_buffer(buffer + ".") 
                    buffer = ""
                    continue
                
                # 3. Check for mid-sentence breaks (Commas/Colons)
                # Only split if we have enough words (e.g. > 5) to keep flow natural
                if token in [",", ":", ";"]:
                    if len(buffer.split()) > 5:
                        await self._flush_buffer(buffer)
                        buffer = ""

            # Flush leftovers
            if buffer.strip():
                await self._flush_buffer(buffer)

            self.messages.append({"role": "assistant", "content": full_response})

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")

    async def _flush_buffer(self, text: str):
        """Helper to clean text and send to TTS queue"""
        clean_text = text.strip()
        # Remove markdown stars if they sneak in
        clean_text = clean_text.replace("*", "")
        
        if len(clean_text) > 1: # Ignore single punctuation
            self.logger.warning(f"Thinking: {clean_text}")
            await self.output_queue.put(clean_text)