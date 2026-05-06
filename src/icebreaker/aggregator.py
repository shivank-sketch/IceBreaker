from .models import Fact, SourceData


class Aggregator:
    def normalize(self, source_data: list[SourceData]) -> list[Fact]:
        raise NotImplementedError
