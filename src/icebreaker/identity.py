from .models import IdentitySet, ProspectInput


class IdentityResolver:
    async def resolve(self, prospect: ProspectInput) -> IdentitySet:
        signals = sum(
            1
            for v in (
                prospect.full_name,
                prospect.linkedin_url,
                prospect.github_username,
                prospect.email,
            )
            if v
        )
        if signals >= 3:
            confidence = "high"
        elif signals == 2:
            confidence = "medium"
        else:
            confidence = "low"

        return IdentitySet(
            linkedin_url=prospect.linkedin_url,
            email=prospect.email,
            full_name=prospect.full_name,
            company=prospect.company,
            github_username=prospect.github_username,
            twitter_handle=prospect.twitter_handle,
            confidence=confidence,
        )
