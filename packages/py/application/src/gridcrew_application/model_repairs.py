"""Fixed repair feedback; original model text and supplier messages never become instructions."""

import json

from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_repairs import ModelRepairDocument

from gridcrew_application import InvalidMutation


def repair_messages(messages: bytes, source: ModelRepairDocument) -> bytes:
    value = decode_json(messages, max_bytes=65536)
    if not isinstance(value, list) or len(value) != 2:
        raise InvalidMutation("Repair requires the original complete acceptance messages")
    value.append(
        {
            "role": "user",
            "content": json.dumps(
                {
                    "profile": "gridcrew.model.structural-feedback.v1",
                    "instructions": (
                        "上一次输出未通过结构校验。请重新完成同一任务,"
                        "只返回符合原 Schema 的 JSON。职责、证据、权限及审批限制保持。"
                    ),
                    "reason_code": source.source.reason_code,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        }
    )
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    decode_json(raw, max_bytes=65536)
    return raw
