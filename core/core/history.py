from dataclasses import dataclass
from typing import Protocol

from .models import Reply, Task


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: str
    text: str
    message_no: int | None = None
    task_id: str | None = None


@dataclass(frozen=True, slots=True)
class ChatSummary:
    text: str
    through_message_no: int


@dataclass(frozen=True, slots=True)
class Context:
    messages: tuple[ChatMessage, ...]
    summary: ChatSummary | None = None


class ChatHistory(Protocol):
    async def list_messages(self, user_id: int) -> list[ChatMessage]: ...

    async def load_context(self, user_id: int) -> Context: ...

    async def find_answer(self, task: Task) -> Reply | None: ...

    async def save_turn(self, task: Task, reply: Reply) -> Reply: ...

    async def save_summary(
        self, user_id: int, summary: ChatSummary, previous_message_no: int | None
    ) -> bool: ...
