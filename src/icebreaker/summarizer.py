from .models import Fact, IceBreaker


class Summarizer:
    def __init__(self, api_key: str, model: str = "claude-sonnet-4-6") -> None:
        self.api_key = api_key
        self.model = model

    async def summarize(self, facts: list[Fact]) -> list[IceBreaker]:
        raise NotImplementedError
