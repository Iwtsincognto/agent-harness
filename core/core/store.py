class Store:
    def __init__(self):
        self._locked: set[int] = set()

    def acquire(self, user_id: int) -> bool:
        if user_id in self._locked:
            return False
        self._locked.add(user_id)
        return True

    def release(self, user_id: int) -> None:
        self._locked.discard(user_id)
