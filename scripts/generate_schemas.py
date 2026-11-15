"""Generate external boundary schemas from the actual validation models."""

import json
from pathlib import Path

from aireviewarena.adapters.config import Config
from aireviewarena.adapters.review_output import CONCERN_SCHEMA, PROBE_SCHEMA
from aireviewarena.adapters.transform_config import Adjudication, ErrorInput, HumanValidation


def main():
    target = Path(__file__).resolve().parents[1] / "schemas"
    target.mkdir(exist_ok=True)
    schemas = {
        "experiment_config": Config.model_json_schema(),
        "human_validation": HumanValidation.model_json_schema(),
        "adjudication": Adjudication.model_json_schema(),
        "error_policy": ErrorInput.model_json_schema(),
        "title_prediction": PROBE_SCHEMA,
        "concern": CONCERN_SCHEMA,
    }
    for name, schema in schemas.items():
        (target / (name + ".schema.json")).write_text(json.dumps(schema, indent=2) + "\n")


if __name__ == "__main__":
    main()
