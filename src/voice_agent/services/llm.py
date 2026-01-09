import asyncio
import ollama

from voice_agent.services.base import BaseService
from voice_agent.config import settings

class LLMService(BaseService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="LLM")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
        # Conversation History (Context)
        self.messages = [
            {
                "role": "system", 
                "content": "You are a helpful, concise voice assistant. Keep answers short and conversational."
            }
        ]

    async def process(self):
        while self.is_running:
            text = await self.input_queue.get()
            
            # 1. Add User Input to History
            self.messages.append({"role": "user", "content": text})
            
            # 2. Call Ollama (Streaming Mode)
            # We run this in a thread because the stream iterator can block
            await self._generate_and_stream()
            
            self.input_queue.task_done()

    async def _generate_and_stream(self):
        try:
            # We use the synchronous ollama client inside a thread for safety
            loop = asyncio.get_running_loop()
            
            def run_inference():
                return ollama.chat(
                    model=settings.OLLAMA_MODEL, # e.g., "llama3.2"
                    messages=self.messages,
                    stream=True
                )

            # Get the generator
            stream = await loop.run_in_executor(None, run_inference)
            
            # Buffer to hold incomplete sentences
            sentence_buffer = ""
            full_response = ""

            # Iterate through the stream chunks
            for chunk in stream:
                token = chunk['message']['content']
                sentence_buffer += token
                full_response += token
                
                # CHECK: Did we hit a sentence end?
                # We check for basic punctuation.
                if token in [".", "?", "!", "\n"]:
                    # Clean up the sentence
                    sentence = sentence_buffer.strip()
                    if sentence:
                        self.logger.info(f"Thinking: {sentence}")
                        await self.output_queue.put(sentence)
                        sentence_buffer = "" # Reset buffer
            
            # Flush any remaining text (e.g., if the AI didn't end with punctuation)
            if sentence_buffer.strip():
                await self.output_queue.put(sentence_buffer.strip())

            # 3. Add AI Response to History (so it remembers what it said)
            self.messages.append({"role": "assistant", "content": full_response})

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")