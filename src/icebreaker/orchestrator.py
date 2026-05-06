from .connectors.base import Connector
from .models import IdentitySet, SourceData


class Orchestrator:
    def __init__(self, connectors: list[Connector], timeout_seconds: float = 8.0) -> None:
        self.connectors = connectors
        self.timeout_seconds = timeout_seconds

    async def run(self, identity: IdentitySet) -> list[SourceData]:
        raise NotImplementedError
