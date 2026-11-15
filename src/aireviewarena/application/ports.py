from typing import Protocol

from aireviewarena.domain.models import ModelRequest, ProviderCapabilities, RawProviderResponse


class ReviewProvider(Protocol):
    def capabilities(self) -> ProviderCapabilities: ...

    async def complete(self, request: ModelRequest) -> RawProviderResponse: ...
