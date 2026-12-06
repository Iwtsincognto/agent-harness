from collections import OrderedDict

DEFAULT_MAX_DONE = 10_000


class Store:
    def __init__(self, max_done: int = DEFAULT_MAX_DONE):
        self._max_done = max(1, max_done)
        self._done: OrderedDict[str, None] = OrderedDict()
        self._locked: set[int] = set()

    def is_done(self, task_id: str) -> bool:
        return task_id in self._done

    def mark_done(self, task_id: str) -> None:
        if task_id in self._done:
            self._done.move_to_end(task_id)
            return
        self._done[task_id] = None
        while len(self._done) > self._max_done:
            self._done.popitem(last=False)

    def acquire(self, user_id: int) -> bool:
        if user_id in self._locked:
            return False
        self._locked.add(user_id)
        return True

    def release(self, user_id: int) -> None:
        self._locked.discard(user_id)
