import pytest

from core.history import ChatMessage, ChatSummary, Context
from core.models import Reply, Task


class FakeHistory:
    def __init__(self):
        self.messages: dict[int, list[ChatMessage]] = {}
        self.summaries: dict[int, ChatSummary] = {}
        self.answers: dict[tuple[int, str, str], Reply] = {}
        self.reads: list[int] = []

    async def list_messages(self, user_id: int) -> list[ChatMessage]:
        self.reads.append(user_id)
        return list(self.messages.get(user_id, []))

    async def load_context(self, user_id: int) -> Context:
        messages = await self.list_messages(user_id)
        summary = self.summaries.get(user_id)
        if summary is not None:
            messages = [
                message for message in messages
                if message.message_no is None or message.message_no > summary.through_message_no
            ]
        return Context(messages=tuple(messages), summary=summary)

    async def find_answer(self, task: Task) -> Reply | None:
        return self.answers.get((task.user_id, task.source, task.task_id))

    async def save_turn(self, task: Task, reply: Reply) -> Reply:
        self.answers[(task.user_id, task.source, task.task_id)] = reply
        self.messages.setdefault(task.user_id, []).extend(
            [ChatMessage("user", task.text), ChatMessage("assistant", reply.text)]
        )
        return reply

    async def save_summary(
        self, user_id: int, summary: ChatSummary, previous_message_no: int | None
    ) -> bool:
        previous = self.summaries.get(user_id)
        if previous_message_no != (previous.through_message_no if previous else None):
            return False
        self.summaries[user_id] = summary
        return True


@pytest.fixture
def history() -> FakeHistory:
    return FakeHistory()
