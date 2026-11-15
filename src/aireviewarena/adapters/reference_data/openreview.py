import datetime as dt
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from jsonschema import Draft202012Validator

from aireviewarena.adapters.storage.filesystem import atomic_write, digest, read_json, write_json
from aireviewarena.domain.rubric import rating_number

API = "https://api2.openreview.net"
GUIDE = "https://iclr.cc/Conferences/2025/ReviewerGuide"


def _value(value):
    return value.get("value") if isinstance(value, dict) else value


def extract_official_schema(invitation):
    content = _official_content(invitation)
    properties, required = {}, []
    for name, definition in content.items():
        if _fixed_official_field(name, definition):
            continue
        properties[name] = _field_schema(definition)
        if not (
            definition.get("optional", False) or _field_param(definition).get("optional", False)
        ):
            required.append(name)
    _validate_rating_choices(properties)
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _official_content(invitation):
    for path in (
        ("edit", "note", "content"),
        ("edit", "invitation", "edit", "note", "content"),
        ("reply", "content"),
    ):
        value = invitation
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if isinstance(value, dict):
            return value
    raise ValueError("Official invitation does not contain a recognized review form")


def _validate_rating_choices(properties):
    choices = properties.get("rating", {}).get("enum")
    if not choices:
        raise ValueError("Official paper rating choices could not be verified")
    for option in choices:
        rating_number(option)


def _fixed_official_field(name, definition):
    return (
        name in {"title", "review"}
        and "value" in definition
        and not isinstance(definition["value"], dict)
    )


def _field_param(definition):
    value = definition.get("value", {})
    return value.get("param", {}) if isinstance(value, dict) else {}


def _field_schema(definition):
    param = _field_param(definition)
    options = param.get("enum", definition.get("value-radio", definition.get("value-dropdown")))
    kind = param.get("type")
    schema: dict[str, Any]
    if kind == "string[]":
        schema = {"type": "array", "items": {"type": "string"}}
    elif kind in {"string", "integer", "number", "boolean"}:
        schema = {"type": kind}
    elif "value-regex" in definition:
        schema = {"type": "string"}
    elif options is not None:
        schema = {}
    else:
        raise ValueError(
            f"Unsupported official field; manual schema implementation required: {definition}"
        )
    if "description" in definition:
        schema["description"] = definition["description"]
    if options is not None:
        target = schema["items"] if kind == "string[]" else schema
        target.update(_enum_schema(options))
    _field_constraints(schema, param)
    return schema


def _enum_schema(options):
    if isinstance(options, dict):
        options = [{"value": value, "description": label} for value, label in options.items()]
    if not isinstance(options, list) or not options:
        raise ValueError("Official enum must contain allowed values")
    if any(isinstance(option, dict) and "value" not in option for option in options):
        raise ValueError("Official enum option lacks its value")
    schema = {"enum": [_value(option) for option in options]}
    if any(isinstance(option, dict) and "description" in option for option in options):
        schema["oneOf"] = [
            {"const": _value(option), "description": option.get("description", "")}
            if isinstance(option, dict)
            else {"const": option}
            for option in options
        ]
    return schema


def _field_constraints(schema, param):
    for key in ("minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems"):
        if key in param:
            schema[key] = param[key]
    if "range" in param and schema.get("type") in {"integer", "number"}:
        bounds = param["range"]
        if not isinstance(bounds, list) or len(bounds) != 2:
            raise ValueError("Unsupported official numeric range")
        schema.update(minimum=bounds[0], maximum=bounds[1])


def _get(client, path, params):
    token = os.environ.get("OPENREVIEW_TOKEN")
    headers = {"Authorization": "Bearer " + token} if token else {}
    response = client.get(API + path, params=params, headers=headers)
    response.raise_for_status()
    return response.json(), response.content, str(response.url)


def sync_reference(venue: str, output: Path, forums=()):
    if venue != "ICLR.cc/2025/Conference":
        raise ValueError("First reference adapter is restricted to ICLR 2025")
    output.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=60, follow_redirects=False) as client:
        group, raw, source = _get(client, "/groups", {"id": venue})
        atomic_write(output / "venue_group.raw.json", raw)
        invitations, invitation_raw, invitation_url = _official_form(client, venue, forums, output)
        found = invitations.get("invitations", [])
        if len(found) != 1:
            raise ValueError(
                "Cannot uniquely identify official review invitation; no official snapshot created"
            )
        invitation = found[0]
        schema = extract_official_schema(invitation)
        guide = client.get(GUIDE)
        guide.raise_for_status()
        atomic_write(output / "official_invitation.raw.json", invitation_raw)
        atomic_write(output / "reviewer_guide.html", guide.content)
        snapshot = {
            "official": True,
            "verified": True,
            "venue": venue,
            "fetched_at": dt.datetime.now(dt.UTC).isoformat(),
            "source_url": invitation_url,
            "source_invitation_id": invitation["id"],
            "group_source_url": source,
            "raw_file": "official_invitation.raw.json",
            "source_sha256": digest(invitation_raw),
            "guidelines_file": "reviewer_guide.html",
            "guidelines_sha256": digest(guide.content),
            "guidelines_source_url": GUIDE,
            "official_schema": schema,
            "rating_allowed_values": schema["properties"]["rating"]["enum"],
        }
        write_json(output / "iclr2025_review_form.json", snapshot)
        for forum in forums:
            _sync_forum(client, venue, forum, output, snapshot)
    return {
        "rubric_snapshot": str(output / "iclr2025_review_form.json"),
        "official": True,
        "forum_count": len(forums),
        "group_verified": bool(group.get("groups")),
    }


def _official_form(client, venue, forums, output):
    try:
        result = _get(
            client, "/invitations", {"id": venue + "/-/Official_Review", "expired": "true"}
        )
        if result[0].get("invitations"):
            return result
    except httpx.HTTPStatusError as error:
        if error.response.status_code not in {403, 404} or not forums:
            raise
        atomic_write(output / "super_invitation_error.json", error.response.content)
    if not forums:
        raise ValueError(
            "No public parent form; supply --forum for archived official submission forms"
        )
    forms = [_submission_form(client, venue, forum, output) for forum in forums]
    schemas = [extract_official_schema(form[0]["invitations"][0]) for form in forms]
    if any(schema != schemas[0] for schema in schemas[1:]):
        raise ValueError("Official submission schemas disagree; no unified rubric snapshot created")
    return forms[0]


def _submission_form(client, venue, forum, output):
    from aireviewarena.adapters.storage.filesystem import safe_id

    safe_id(forum)
    data, raw, _ = _get(client, "/invitations", {"replyForum": forum, "type": "note", "limit": 100})
    atomic_write(output / "forum_forms" / forum / "public_invitations.raw.json", raw)
    pattern = re.escape(venue) + r"/(Submission\d+)/-/Public_Comment"
    matches = {
        match[1]
        for item in data.get("invitations", [])
        if (match := re.fullmatch(pattern, item.get("id", "")))
    }
    if len(matches) != 1:
        raise ValueError(f"Cannot uniquely map forum to an official submission: {forum}")
    identifier = venue + "/" + matches.pop() + "/-/Official_Review"
    result = _get(client, "/invitations", {"id": identifier, "expired": "true"})
    found = result[0].get("invitations", [])
    if len(found) != 1 or found[0].get("id") != identifier:
        raise ValueError(f"Cannot verify the public official submission form: {forum}")
    atomic_write(output / "forum_forms" / forum / "official_review.raw.json", result[1])
    return result


def _sync_forum(client, venue, forum, output, snapshot):
    from aireviewarena.adapters.storage.filesystem import safe_id

    safe_id(forum)
    all_notes, offset = [], 0
    while True:
        data, raw, source = _get(
            client, "/notes", {"forum": forum, "limit": 1000, "offset": offset}
        )
        atomic_write(output / "forums" / forum / f"notes-{offset}.raw.json", raw)
        notes = data.get("notes", [])
        all_notes.extend(notes)
        if len(notes) < 1000:
            break
        offset += len(notes)
    reviews = [
        note
        for note in all_notes
        if any(
            re.fullmatch(re.escape(venue) + r"/Submission\d+/-/Official_Review", inv)
            for inv in note.get("invitations", [note.get("invitation", "")])
        )
    ]
    ratings = []
    for review in reviews:
        value = _value(review.get("content", {}).get("rating"))
        if value not in snapshot["rating_allowed_values"]:
            raise ValueError("Review rating is outside frozen official form")
        ratings.append(str(rating_number(value)))
    write_json(
        output / "forums" / forum / "reference.json",
        {
            "forum_id": forum,
            "snapshot": "latest_public_snapshot",
            "source_url": source,
            "fetched_at": snapshot["fetched_at"],
            "ratings": ratings,
            "reviews": [
                {
                    "note_id": n["id"],
                    "rating": _value(n["content"]["rating"]),
                    "cdate": n.get("cdate"),
                    "mdate": n.get("mdate"),
                }
                for n in reviews
            ],
            "other_note_ids": [n["id"] for n in all_notes if n not in reviews],
            "version_match": "unverified",
            "raw_notes_hash": digest(all_notes),
        },
    )


def load_rubric(path: Path, allow_fixture: bool):
    data = read_json(path)
    if not data.get("official"):
        if not allow_fixture or not data.get("fixture"):
            raise ValueError("Unverified/fixture rubric cannot authorize formal review")
    else:
        _verify_official(path, data)
    schema = data["official_schema"]
    Draft202012Validator.check_schema(schema)
    allowed = schema["properties"]["rating"]["enum"]
    if data["rating_allowed_values"] != allowed:
        raise ValueError("Rubric summary disagrees with official schema")
    if len(allowed) < 2:
        raise ValueError("Rating scale requires at least two choices")
    for value in allowed:
        rating_number(value)
    return data


def _verify_official(path, data):
    if not data.get("verified") or data.get("venue") != "ICLR.cc/2025/Conference":
        raise ValueError("Official rubric verification incomplete")
    raw = (path.parent / data["raw_file"]).read_bytes()
    if digest(raw) != data["source_sha256"]:
        raise ValueError("Official rubric raw hash mismatch")
    found = read_json(path.parent / data["raw_file"])["invitations"]
    if len(found) != 1:
        raise ValueError("Official snapshot must archive exactly one source invitation")
    invitation = found[0]
    _verify_invitation_source(data, invitation)
    if extract_official_schema(invitation) != data["official_schema"]:
        raise ValueError("Rubric schema differs from archived official invitation")
    guide = (path.parent / data["guidelines_file"]).read_bytes()
    if digest(guide) != data["guidelines_sha256"]:
        raise ValueError("Guidelines snapshot hash mismatch")


def _verify_invitation_source(data, invitation):
    invitation_id = invitation.get("id", "")
    if not re.fullmatch(
        r"ICLR\.cc/2025/Conference/(?:Submission\d+/)?-/Official_Review", invitation_id
    ):
        raise ValueError("Not an official paper review invitation")
    source = urlsplit(data["source_url"])
    source_id = parse_qs(source.query).get("id")
    if (
        source.scheme != "https"
        or source.netloc != "api2.openreview.net"
        or source.path != "/invitations"
        or source_id != [invitation_id]
        or data.get("source_invitation_id", invitation_id) != invitation_id
    ):
        raise ValueError("Official source URL/invitation ID mismatch")
