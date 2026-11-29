"""Runs the booking graph per task: start, resume with a user decision, inspect waits."""

import asyncio
from collections import defaultdict
from dataclasses import dataclass

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent.graph import GraphDeps, build_graph
from app.agent.intent import BookingIntent


@dataclass
class Outcome:
    task_id: str
    waiting_for: dict | None  # interrupt payload, e.g. {"type": "confirm_slot", ...}
    state: dict

    @property
    def status(self) -> str:
        return "waiting" if self.waiting_for else self.state.get("status", "unknown")


class BookingRunner:
    def __init__(self, deps: GraphDeps, checkpointer: BaseCheckpointSaver | None = None):
        self.deps = deps
        self.checkpointer = checkpointer or InMemorySaver()
        self.graph = build_graph(deps).compile(checkpointer=self.checkpointer)
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def forget(self, user_id: int, task_ids: list[str]) -> None:
        """Delete a user's graph checkpoints and booking-ledger entries (/deletemydata)."""
        for tid in task_ids:
            await self.checkpointer.adelete_thread(tid)
        await self.deps.ledger.delete_user(user_id)

    @staticmethod
    def _cfg(task_id: str) -> dict:
        return {"configurable": {"thread_id": task_id}}

    def _outcome(self, task_id: str, result: dict) -> Outcome:
        intr = result.get("__interrupt__")
        waiting = intr[0].value if intr else None
        state = {k: v for k, v in result.items() if k != "__interrupt__"}
        return Outcome(task_id, waiting, state)

    async def start(
        self, task_id: str, user_id: int, intent: BookingIntent, full_name: str
    ) -> Outcome:
        async with self._locks[task_id]:
            result = await self.graph.ainvoke(
                {
                    "task_id": task_id,
                    "user_id": user_id,
                    "full_name": full_name,
                    "intent": intent.model_dump(mode="json"),
                },
                self._cfg(task_id),
            )
            return self._outcome(task_id, result)

    async def waiting_for(self, task_id: str) -> dict | None:
        snap = await self.graph.aget_state(self._cfg(task_id))
        return snap.interrupts[0].value if snap.interrupts else None

    async def resume(self, task_id: str, value: str, expect: str | None = None) -> Outcome | None:
        """Resume with the user's answer. Returns None if the task isn't waiting for `expect`
        (e.g. a button pressed twice) — the caller tells the user it was already handled."""
        async with self._locks[task_id]:
            current = await self.waiting_for(task_id)
            if current is None or (expect and current.get("type") != expect):
                return None
            result = await self.graph.ainvoke(Command(resume=value), self._cfg(task_id))
            return self._outcome(task_id, result)
