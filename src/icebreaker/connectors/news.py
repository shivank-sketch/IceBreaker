from ..models import IdentitySet, SourceData


class NewsConnector:
    name = "news"

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    def supports(self, identity: IdentitySet) -> bool:
        return identity.full_name is not None

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        raise NotImplementedError
