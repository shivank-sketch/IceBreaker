from typing import Protocol

from ..models import IdentitySet, SourceData


class Connector(Protocol):
    name: str

    def supports(self, identity: IdentitySet) -> bool: ...

    async def fetch(self, identity: IdentitySet) -> SourceData | None: ...
