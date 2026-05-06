from ..models import IdentitySet, SourceData


class GitHubConnector:
    name = "github"

    def __init__(self, token: str | None = None) -> None:
        self.token = token

    def supports(self, identity: IdentitySet) -> bool:
        return identity.github_username is not None

    async def fetch(self, identity: IdentitySet) -> SourceData | None:
        raise NotImplementedError
