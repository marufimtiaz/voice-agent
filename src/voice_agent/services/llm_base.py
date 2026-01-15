import asyncio
from datetime import datetime
from typing import List, Dict, Any
from voice_agent.services.base import BaseService

class BaseLLMService(BaseService):
    def __init__(self, name: str, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name=name)
        self.input_queue = input_queue
        self.output_queue = output_queue
        self.messages: List[Dict[str, Any]] = []
        self._system_prompt_template: str = ""

    def set_system_prompt(self, prompt: str) -> None:
        """Set and refresh the system prompt with current context."""
        self._system_prompt_template = prompt
        self._refresh_system_prompt()

    def _refresh_system_prompt(self) -> None:
        """Regenerate the system message with current date and time."""
        system_msg = self._build_system_message()
        if not self.messages:
            self.messages = [system_msg]
        else:
            self.messages[0] = system_msg

    def _build_system_message(self) -> Dict[str, str]:
        """Construct the system message with context."""
        now_str = datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")
        content = (
            f"{self._system_prompt_template}\n\n"
            f"Current Date and Time: {now_str}"
        )
        return {"role": "system", "content": content}

    def reset_state(self) -> None:
        """Clear conversation history and update time context."""
        self._refresh_system_prompt()
        if len(self.messages) > 1:
            self.messages = [self.messages[0]]
        self.logger.info("Memory Reset.")

    async def process(self) -> None:
        """Main processing loop for handling input and generating responses."""
        while self.is_running:
            text = await self.input_queue.get()
            self._append_user_message(text)
            await self._reasoning_loop()
            self.input_queue.task_done()

    def _append_user_message(self, text: str) -> None:
        """Append a user message to the conversation history."""
        self.messages.append({"role": "user", "content": text})

    async def _reasoning_loop(self) -> None:
        """Run the reasoning loop for tool usage (max 3 turns)."""
        for _ in range(3):
            should_continue = await self._generate_step()
            if not should_continue:
                break

    async def _generate_step(self) -> bool:
        """
        Implementation-specific generation logic.
        Must return True if loop should continue (tool call), False otherwise.
        """
        raise NotImplementedError

    async def _flush_buffer(self, text: str) -> None:
        """Clean text and send to output queue if appropriate."""
        clean_text = self._clean_text(text)
        if self._is_valid_output(clean_text):
            self.logger.info(f"Speaking: {clean_text}")
            await self.output_queue.put(clean_text)

    def _clean_text(self, text: str) -> str:
        """Remove unwanted characters from text."""
        return text.strip().replace("*", "")

    def _is_valid_output(self, text: str) -> bool:
        """Check if the text is suitable for output."""
        return len(text) > 1

    async def _handle_streaming_token(self, token: str, buffer: str) -> str:
        """
        Smart chunking logic for streaming tokens.
        Returns the updated buffer (empty if flushed).
        """
        buffer += token

        # if self._is_strong_pause(token):
        #     await self._flush_buffer(buffer)
        #     return ""

        # if self._is_fast_ack(buffer):
        #     await self._flush_buffer(buffer + ".")
        #     return ""

        # if self._is_mid_sentence_pause(token, buffer):
        #     await self._flush_buffer(buffer)
        #     return ""

        return buffer

    def _is_strong_pause(self, token: str) -> bool:
        """Check if the token is a strong pause."""
        return token in {".", "?", "!", "\n"}

    def _is_fast_ack(self, buffer: str) -> bool:
        """Check if the buffer is a fast acknowledgment."""
        clean_buffer = buffer.strip().lower()
        return clean_buffer in {"sure", "okay", "yes", "absolutely", "correct"}

    def _is_mid_sentence_pause(self, token: str, buffer: str) -> bool:
        """Check for mid-sentence pauses with sufficient context."""
        return token in {",", ":", ";"} and len(buffer) > 20
