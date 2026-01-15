import asyncio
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

    async def _generate_step(self) -> bool:
        try:
            # We must cast the generic messages to strict OpenAI types because `self.messages`
            # in Base (Dict[str, Any]) is too loose for the OpenAI client signature.
            # In a real app, we might use a typed adapter, but casting is safe here since we control the inputs.
            # noinspection PyTypeChecker
            strict_messages: list[ChatCompletionMessageParam] = self.messages  # type: ignore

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
            
            # FUTURE: Add tool execution here if Cloud needs it
            return False

        except Exception as e:
            self.logger.error(f"LLM Error: {e}")
            return False