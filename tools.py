"""工具身份只来自宿主事件；平台资料以结构化结果回到原主 Agent。"""

import json

from .core.models import Caller


def caller_from_event(event) -> Caller:
    return Caller(
        umo=str(event.unified_msg_origin or ""),
        actor_id=str(event.get_sender_id() or ""),
        is_admin=event.is_admin() is True,
    )


def render(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False, allow_nan=False)


def render_read_view(result: dict, detail: str, list_key: str) -> str:
    """Project read-only candidate results for Agent context, not Page or receipts.

    Never cut serialized JSON, drop rows, or alter stable identifiers/cursors.
    Explicitly report the text fields abbreviated and metadata omitted.
    """
    if detail == "full" or result.get("status") == "failed":
        return render(result)
    data = result.get("data")
    if not isinstance(data, dict) or not isinstance(data.get(list_key), list):
        return render(result)
    rows = data[list_key]
    cap = min(240, max(1, 8000 // max(1, len(rows))))
    truncated = 0
    omitted_mentions = 0

    def shorten(row, key, length):
        nonlocal truncated
        value = row.get(key)
        if isinstance(value, str) and len(value) > length:
            row[key] = value[:length]
            truncated += 1
            fields = row.get("abbreviated_fields")
            row["abbreviated_fields"] = [
                *(fields if isinstance(fields, list) else []),
                key,
            ]

    compact = []
    for raw in rows:
        if not isinstance(raw, dict):
            compact.append(raw)
            continue
        row = dict(raw)
        shorten(row, "title" if list_key == "videos" else "text", cap)
        author = row.get("author")
        if isinstance(author, dict):
            row["author"] = dict(author)
            shorten(row["author"], "nickname", 80)
        if list_key == "comments" and "mentions" in row:
            if row.pop("mentions"):
                row["mentions_omitted"] = True
                omitted_mentions += 1
        compact.append(row)

    return render(
        {
            **result,
            "data": {
                **data,
                list_key: compact,
                "result_view": {
                    "detail": "compact",
                    "truncated_fields": truncated,
                    "omitted_mentions_rows": omitted_mentions,
                    "per_text_field_limit_chars": cap,
                    "row_count": len(compact),
                    "full_detail_available": True,
                },
            },
        }
    )


def invalid_read_detail() -> str:
    from uuid import uuid4

    return render(
        {
            "schema_version": "douyin.result.v1",
            "request_id": uuid4().hex,
            "status": "failed",
            "code": "INVALID_ARGUMENT",
            "source_trust": "untrusted_platform_content",
            "data": {
                "status": "failed",
                "code": "INVALID_ARGUMENT",
                "message": "detail 仅支持 compact 或 full。",
            },
        }
    )
