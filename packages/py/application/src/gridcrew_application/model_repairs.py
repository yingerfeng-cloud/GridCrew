"""Fixed repair feedback; original model text and supplier messages never become instructions."""

import json

from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_repairs import ModelRepairDocument

from gridcrew_application import InvalidMutation

SCHEMA_FEEDBACK_V2 = (
    "依原Schema重答。request_input先列待补参Skill,补齐后再规划读取步骤。"
    "每个必填字段给值、引用或列入missing_inputs。权限审批照旧。"
)


def _disposition_hint(message: object) -> str:
    if not isinstance(message, dict) or message.get("role") != "system":
        return ""
    content = message.get("content")
    if not isinstance(content, str):
        return ""
    try:
        system = decode_json(content, max_bytes=65536)
    except ValueError:
        return ""  # Older system instructions can be plain text.
    governance = system.get("governance") if isinstance(system, dict) else None
    if not isinstance(governance, dict) or governance.get("profile") not in {
        "gridcrew.model.trusted-governance.v17",
        "gridcrew.model.trusted-governance.v18",
    }:
        return ""
    from gridcrew_application.model_messages import DISPOSITION_GUIDANCE

    return " " + DISPOSITION_GUIDANCE.strip()


def repair_messages(messages: bytes, source: ModelRepairDocument) -> bytes:
    value = decode_json(messages, max_bytes=65536)
    if not isinstance(value, list) or len(value) != 2:
        raise InvalidMutation("Repair requires the original complete acceptance messages")
    version = source.feedback_version or 1
    instructions = (
        SCHEMA_FEEDBACK_V2
        if version == 2
        else "上一次输出未通过结构校验。请重新完成同一任务,"
        "只返回符合原 Schema 的 JSON。职责、证据、权限及审批限制保持。"
        + _disposition_hint(value[0])
    )
    value.append(
        {
            "role": "user",
            "content": json.dumps(
                {
                    "profile": f"gridcrew.model.structural-feedback.v{version}",
                    "instructions": instructions,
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
