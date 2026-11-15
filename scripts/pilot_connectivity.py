"""Authorized synthetic smoke only. Read the credential from a non-echoing TTY."""

import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path

from aireviewarena.adapters.config import Provider
from aireviewarena.adapters.providers.deepseek import DeepSeekProvider
from aireviewarena.application.provider_connectivity import connectivity_smoke


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()
    config = Provider(
        kind="deepseek",
        model="deepseek-v4-pro",
        model_snapshot="DeepSeek-V4-Pro-0813",
        max_output_tokens=128,
        context_tokens=1048576,
    )
    pricing = {
        "model": config.model,
        "currency": "USD",
        "as_of": "2026-11-15",
        "source_url": "https://api-docs.deepseek.com/quick_start/pricing/",
        "input_per_million": 1.32,
        "output_per_million": 3.96,
        "cached_input_per_million": 0.044,
    }
    os.environ[config.api_key_env] = getpass.getpass("DeepSeek API key: ")
    try:
        result = asyncio.run(
            connectivity_smoke(args.workspace, config, pricing, DeepSeekProvider(config))
        )
        print(json.dumps(result, ensure_ascii=False))
    finally:
        os.environ.pop(config.api_key_env, None)


if __name__ == "__main__":
    main()
