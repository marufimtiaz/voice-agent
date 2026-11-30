import asyncio
import sys
import os

# Ensure we can import from src
# Only adds "src" to path if running from project root or scripts folder
current_dir = os.path.dirname(os.path.abspath(__file__))
project_root = os.path.abspath(os.path.join(current_dir, ".."))
src_path = os.path.join(project_root, "src")
if src_path not in sys.path:
    sys.path.append(src_path)

from voice_agent.config import settings
from voice_agent.core.database import init_db, get_session
from voice_agent.core.seed import seed_doctors
from voice_agent.services.local.llm import LocalLLMService
from voice_agent.core.models import Appointment
from sqlmodel import select

async def monitor_output(queue: asyncio.Queue):
    """Prints agent responses in real-time."""
    while True:
        text = await queue.get()
        # Print with some color (Green)
        # Use simple print to avoid messy overwrites, user wanted "natural"
        print(f"\n\033[92mAgent:\033[0m {text}") 
        queue.task_done()

# Cancelling keeps the row with status "cancelled", so show every row's status.
_STATUS_MARKS = {"scheduled": "✅", "cancelled": "❌", "completed": "✔"}

async def appointment_lines() -> list[str]:
    """One line per appointment for the `db` command, oldest first."""
    async for session in get_session():
        result = await session.execute(select(Appointment).order_by(Appointment.start_time))
        appointments = result.scalars().all()
        if not appointments:
            return ["No appointments yet."]
        return [
            f"{_STATUS_MARKS.get(appt.status, '?')} ID {appt.id} | {appt.status} | "
            f"{appt.start_time} | Patient: {appt.patient_name}"
            for appt in appointments
        ]
    return ["Database session failed."]

async def main():
    print("--- Hospital Agent CLI Test ---")
    print("Initializing Database...")
    await init_db()
    # Same rule as the server: SEED_DB=false leaves the database as it is.
    if settings.SEED_DB:
        await seed_doctors()

    # Mock Queues
    input_q = asyncio.Queue()
    output_q = asyncio.Queue()

    # Initialize Service
    llm = LocalLLMService(input_q, output_q)
    
    # Start Agent in Background
    # We use create_task because llm.start() is an infinite loop
    agent_task = asyncio.create_task(llm.start())
    # Start Monitor
    monitor_task = asyncio.create_task(monitor_output(output_q))

    print("\n\033[94mINFO: Type your message and press Enter.\033[0m")
    print("\033[94mCOMMANDS: 'quit' to exit, 'db' to view appointments.\033[0m")
    
    while True:
        try:
            # Simple non-blocking input wrapper
            text = await asyncio.to_thread(input, "\n\033[1mYou > \033[0m")
            text = text.strip()
            
            if text.lower() in ["quit", "exit"]:
                break
                
            if text.lower() == "db":
                print("\n--- DATABASE CHECK ---")
                for line in await appointment_lines():
                    print(line)
                print("----------------------")
                continue

            if not text:
                continue

            # Send to LLM
            await input_q.put(text)
            
            # Wait a bit so the logs don't mess up the input line immediately
            await asyncio.sleep(0.2)
            
        except (KeyboardInterrupt, EOFError):
            break

    # Cleanup
    llm.is_running = False
    agent_task.cancel()
    monitor_task.cancel()
    print("\nBye!")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
