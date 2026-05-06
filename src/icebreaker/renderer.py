from .models import Brief


class TerminalRenderer:
    def render(self, brief: Brief) -> str:
        raise NotImplementedError
