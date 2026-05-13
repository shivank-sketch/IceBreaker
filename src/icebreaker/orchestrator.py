import asyncio

from .connectors.base import Connector
from .models import IdentitySet, SourceData


class Orchestrator:
    def __init__(self, connectors: list[Connector], timeout_seconds: float = 8.0) -> None:
        self.connectors = connectors
        self.timeout_seconds = timeout_seconds

    async def run(self, identity: IdentitySet) -> list[SourceData]:
        active = [c for c in self.connectors if c.supports(identity)]
        if not active:
            return []

        async def _run_one(c: Connector) -> SourceData | None:
            try:
                return await asyncio.wait_for(c.fetch(identity), timeout=self.timeout_seconds)
            except Exception:
                return None

        results = await asyncio.gather(*(_run_one(c) for c in active))
        return [r for r in results if r is not None and (r.facts or r.raw)]
