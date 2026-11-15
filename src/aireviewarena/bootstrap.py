from aireviewarena.adapters.providers.deepseek import DeepSeekProvider
from aireviewarena.adapters.providers.fake import FakeProvider
from aireviewarena.adapters.providers.openai_compatible import OpenAICompatibleProvider


def make_provider(config):
    factories = {
        "fake": lambda: FakeProvider(config.context_tokens),
        "deepseek": lambda: DeepSeekProvider(config),
        "openai_compatible": lambda: OpenAICompatibleProvider(config),
    }
    return factories[config.kind]()
