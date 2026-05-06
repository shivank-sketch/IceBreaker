from .models import IdentitySet, ProspectInput


class IdentityResolver:
    async def resolve(self, prospect: ProspectInput) -> IdentitySet:
        raise NotImplementedError
