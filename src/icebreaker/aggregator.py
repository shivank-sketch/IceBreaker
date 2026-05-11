from .models import Fact, SourceData


class Aggregator:
    def normalize(self, source_data: list[SourceData]) -> list[Fact]:
        seen: dict[tuple[str, str], Fact] = {}
        for sd in source_data:
            for fact in sd.facts:
                key = (fact.kind, fact.content.strip().lower()[:80])
                existing = seen.get(key)
                if existing is None or fact.confidence > existing.confidence:
                    seen[key] = fact

        def sort_key(f: Fact) -> tuple[int, float, float]:
            kind_rank = {
                "Bio": 0,
                "Role": 1,
                "Achievement": 2,
                "Activity": 3,
                "Mention": 4,
                "Topic": 5,
            }.get(f.kind, 9)
            ts = f.date.timestamp() if f.date else 0.0
            return (kind_rank, -f.confidence, -ts)

        return sorted(seen.values(), key=sort_key)
