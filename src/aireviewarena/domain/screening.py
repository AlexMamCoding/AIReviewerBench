import json
from decimal import ROUND_HALF_UP, Decimal

from aireviewarena.domain.models import ProbePrediction


def strict_json(raw: str):
    text = raw.strip()
    if text.startswith("```json\n") and text.endswith("```"):
        text = text[8:-3].strip()
    elif text.startswith("```\n") and text.endswith("```"):
        text = text[4:-3].strip()
    return json.loads(
        text, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique_object
    )


def _reject_constant(value):
    raise ValueError(f"Non-finite JSON number: {value}")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_prediction(raw: str, minimum: Decimal, maximum: Decimal) -> ProbePrediction:
    data = strict_json(raw)
    required = {"predicted_mean_rating", "abstain", "basis"}
    if not isinstance(data, dict) or set(data) != required:
        raise ValueError("Title prediction fields do not match schema")
    if type(data["abstain"]) is not bool or not isinstance(data["basis"], str):
        raise ValueError("Invalid abstention or basis")
    value = _prediction_value(data["predicted_mean_rating"], minimum, maximum)
    if data["abstain"] != (value is None):
        raise ValueError("Abstention and prediction contradict each other")
    return ProbePrediction(value, data["abstain"], data["basis"])


def _prediction_value(value, minimum, maximum):
    if value is None:
        return None
    if type(value) not in (int, Decimal):
        raise ValueError("Prediction must be a JSON number")
    number = Decimal(value)
    if not number.is_finite() or not minimum <= number <= maximum:
        raise ValueError("Prediction outside rating range")
    return number


def title_gate(prediction: ProbePrediction, ratings: tuple[Decimal, ...]) -> str:
    if prediction.abstain or not ratings:
        return "title_probe_indeterminate"
    mean = sum(ratings, Decimal(0)) / len(ratings)
    quantum = Decimal("0.1")
    target = mean.quantize(quantum, rounding=ROUND_HALF_UP)
    forecast = prediction.predicted_mean_rating
    if forecast is None:
        return "title_probe_indeterminate"
    if forecast.quantize(quantum, rounding=ROUND_HALF_UP) == target:
        return "title_match_excluded"
    return "title_probe_unflagged"
