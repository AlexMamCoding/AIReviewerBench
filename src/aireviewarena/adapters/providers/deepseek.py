from aireviewarena.adapters.providers.openai_compatible import OpenAICompatibleProvider
from aireviewarena.domain.models import ProviderCapabilities


class DeepSeekProvider(OpenAICompatibleProvider):
    def capabilities(self):
        return ProviderCapabilities(
            "deepseek", True, True, self.config.context_tokens, ("enabled", "disabled")
        )

    def payload(self, request):
        payload = super().payload(request)
        payload["thinking"] = {"type": self.config.thinking_mode}
        return payload
