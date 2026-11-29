"""Example transform — strip reasoning fields from assistant messages.

Drop this style of file into data/transforms/ and reference it by name via
the X-Atlas-Transforms header or the ``default`` key in pipeline.json.
"""


def transform_request(body: dict, ctx: dict) -> dict | None:
    for msg in body.get("messages", []):
        if not isinstance(msg, dict):
            continue
        msg.pop("reasoning_content", None)
        msg.pop("reasoning", None)
    return body