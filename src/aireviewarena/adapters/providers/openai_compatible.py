import os

import httpx

from aireviewarena.domain.models import ProviderCapabilities, RawProviderResponse


class ProviderError(Exception):
    def __init__(
        self, message, transient=False, status_code=None, raw_body=None, delivery_unknown=False
    ):
        super().__init__(message)
        self.transient = transient
        self.status_code = status_code
        self.raw_body = raw_body
        self.delivery_unknown = delivery_unknown


class OpenAICompatibleProvider:
    def __init__(self, config, transport=None):
        self.config = config
        self.transport = transport

    def capabilities(self):
        return ProviderCapabilities(
            self.config.kind, True, True, self.config.context_tokens, ("disabled",)
        )

    def payload(self, request):
        messages: list[dict[str, object]] = [
            {"role": role, "content": text} for role, text in request.messages
        ]
        if request.image_inputs:
            messages[-1]["content"] = [
                {"type": "text", "text": request.messages[-1][1]},
                *(
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{image.mime_type};base64,{image.data_base64}",
                            "detail": "original",
                        },
                    }
                    for image in request.image_inputs
                ),
            ]
        payload = {
            "model": self.config.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
            "tool_choice": "none",
            "max_tokens": self.config.max_output_tokens,
            "stream": False,
        }
        if self.config.temperature is not None:
            payload["temperature"] = self.config.temperature
        return payload

    async def complete(self, request):
        key = os.environ.get(self.config.api_key_env)
        if not key:
            raise ProviderError(
                f"Missing credential environment variable: {self.config.api_key_env}"
            )
        try:
            async with httpx.AsyncClient(
                timeout=self.config.timeout_seconds,
                transport=self.transport,
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    self.config.base_url.rstrip("/") + "/chat/completions",
                    json=self.payload(request),
                    headers={"Authorization": "Bearer " + key},
                )
        except (httpx.ConnectTimeout, httpx.ConnectError) as error:
            raise ProviderError(type(error).__name__, transient=True) from error
        except (httpx.TimeoutException, httpx.NetworkError) as error:
            raise ProviderError(type(error).__name__, delivery_unknown=True) from error
        if response.status_code != 200:
            transient = response.status_code in {408, 429, 500, 502, 503, 504}
            raise ProviderError(
                f"Provider HTTP {response.status_code}",
                transient,
                response.status_code,
                response.text,
            )
        return RawProviderResponse(
            response.text, response.status_code, response.headers.get("x-request-id")
        )
