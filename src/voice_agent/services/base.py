from abc import ABC, abstractmethod
import asyncio

from voice_agent.core.logger import get_logger


class BaseService(ABC):
    def __init__(self, name: str):
        self.logger = get_logger(name)
        self.is_running = False

    @abstractmethod
    async def process(self):
        """Main logic loop."""
        pass

    async def start(self):
        self.is_running = True
        self.logger.debug("Service Started")
        try:
            await self.process()
        except asyncio.CancelledError:
            self.logger.debug("Service Stopped")
        except Exception as e:
            self.logger.error(f"Service Crashed: {e}")
            self.is_running = False

    async def stop(self):
        self.is_running = False