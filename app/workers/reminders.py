"""Due-reminder scanning (runs inside the Celery worker, alongside slot monitoring).

The worker never contacts Nusuk or any site here: it only moves due reminders forward and
publishes a `reminder_due` event on the same Redis list the bot already consumes
(`navigo:events`). The bot renders and sends the Telegram message.
"""

import logging
import time
from collections.abc import Callable

from app.agent.reminders import ReminderStore

log = logging.getLogger(__name__)


class ReminderService:
    def __init__(
        self,
        store: ReminderStore,
        events,
        *,
        max_batch: int = 50,
        clock: Callable[[], float] = time.time,
    ):
        self.store = store
        self.events = events
        self.max_batch = max_batch
        self.clock = clock

    def run_due(self) -> dict[str, int]:
        counts = {"fired": 0}
        for fired in self.store.fire_due(self.clock(), self.max_batch):
            r = fired.reminder
            if r.chat_id is None:
                continue
            self.events.publish(
                {
                    "type": "reminder_due",
                    "reminder_id": r.id,
                    "user_id": r.user_id,
                    "chat_id": r.chat_id,
                    "lang": r.lang,
                    "kind": r.kind,
                    "topic": r.topic,
                    "note": r.note,
                    "lead_hours": fired.lead_hours,
                    "permit_at": r.permit_at,
                }
            )
            counts["fired"] += 1
            log.info("reminder %s fired (kind=%s lead=%s)", r.id, r.kind, fired.lead_hours)
        return counts
