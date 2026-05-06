import argparse
import asyncio

from .models import ProspectInput


async def run(prospect: ProspectInput) -> None:
    raise NotImplementedError


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate a sales ice-breaker brief for a prospect."
    )
    parser.add_argument("--email")
    parser.add_argument("--name")
    parser.add_argument("--company")
    parser.add_argument("--linkedin")
    args = parser.parse_args()

    prospect = ProspectInput(
        email=args.email,
        full_name=args.name,
        company=args.company,
        linkedin_url=args.linkedin,
    )
    asyncio.run(run(prospect))


if __name__ == "__main__":
    main()
