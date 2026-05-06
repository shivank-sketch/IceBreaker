from typing import Any


class Cache:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    def get(self, key: str) -> Any | None:
        raise NotImplementedError

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        raise NotImplementedError
