"""Example trusted skills. The same responders can be used directly by the baseline."""

import re


def concerns(obs):
    found = {}
    for e in obs["events"]:
        for j in e["payload"].get("judgments", []):
            found[j["id"]] = j
    return found


def propose(kind, target, **payload):
    return {"type": kind, "target_id": target, "payload": payload}


def author_evidence(obs, params, tools):
    issues = concerns(obs)
    if not issues:
        return {"status": "abstain", "action_proposals": []}
    relevant = [e for e in obs["events"] if e["type"] in ("request_evidence", "post_author_reply")]
    pending = [
        e
        for i, e in enumerate(relevant)
        if e["type"] == "request_evidence"
        and not any(
            x["target_id"] == e["target_id"] and x["type"] == "post_author_reply"
            for x in relevant[i + 1 :]
        )
    ]
    if pending:
        target, question = pending[-1]["target_id"], pending[-1]["payload"]["text"]
    else:
        answered = {e["target_id"] for e in relevant if e["type"] == "post_author_reply"}
        target = next((k for k in issues if k not in answered), None)
        if target is None:
            return {"status": "abstain", "action_proposals": []}
        question = issues[target]["claim"]
    words = set(re.findall(r"\w+", question.lower()))
    for a in obs["materials"]:
        if a["public"] or not a["topics"] or not any(t.lower() in words for t in a["topics"]):
            continue
        v = a["version_id"]
        if a["kind"] == "revision" and a["parent_version_id"] == obs["paper"]:
            action = propose(
                "publish_revision", "paper", base_version_id=obs["paper"], version_id=v
            )
        elif a["kind"] == "attachment" and "read_material" in tools:
            ref = {"version_id": v, "locator": a["locators"][0]}
            item = tools["read_material"](ref)
            action = propose(
                "post_author_reply", target, text=item["text"], refs=[ref], release=[v]
            )
        else:
            continue
        return {"status": "ok", "action_proposals": [action]}
    return {
        "status": "ok",
        "action_proposals": [
            propose(
                "post_author_reply",
                target,
                text="I have no additional registered material for this question.",
                refs=[],
                release=[],
            )
        ],
    }


def reviewer_question(obs, params, tools):
    asked = {e["target_id"] for e in obs["events"] if e["type"] == "request_evidence"}
    for key, j in concerns(obs).items():
        if key not in asked and j["premise"] == "valid" and j["status"] == "open":
            return {
                "status": "ok",
                "action_proposals": [
                    propose(
                        "request_evidence",
                        key,
                        text=params.get("prefix", "Please provide evidence for") + " " + j["claim"],
                    )
                ],
            }
    return {"status": "abstain", "action_proposals": []}
