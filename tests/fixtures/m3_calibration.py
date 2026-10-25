"""Synthetic calibration software fixtures. No account, secret, model or database proof."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from gridcrew_contracts.model_calibration import (
    CALIBRATION_REFERENCE_PRICE_SHA256,
    CalibrationNativeContext,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationSend,
    CalibrationTask,
    calibration_identity,
)
from gridcrew_contracts.model_reference_prices import QWEN38_REFERENCE_PRICE_SNAPSHOT
from gridcrew_contracts.model_targets import ModelTargetDescriptor


def plan(
    *,
    targets: int = 2,
    binding_id: UUID | None = None,
    tenant_id: UUID | None = None,
    primary: str = "qwen3.7-flash-2026-07-15",
) -> CalibrationPlan:
    if primary not in {"qwen3.7-flash-2026-07-15", "qwen3.8-flash"}:
        raise ValueError("Synthetic fixture requires an explicitly supported primary")
    successor = primary == "qwen3.8-flash"
    run, binding = uuid4(), binding_id or uuid4()
    now = datetime.now(UTC)
    descriptions = (
        (
            "bailian.cn.qwen38flash.v1" if successor else "bailian.cn.flash.20260715",
            "bailian_cn_chat_v1",
            primary,
            "https://dashscope.aliyuncs.com/compatible-mode/v1",
            "env:GRIDCREW_M3_BAILIAN_API_KEY",
            "bailian-cn-qwen38flash-reference-20261025-v1"
            if successor
            else "bailian-cn-flash-reference-20261012-v1",
        ),
        (
            "ark.cn.lite.260915",
            "ark_cn_chat_v3",
            "doubao-seed-2-1-lite-260915",
            "https://ark.cn-beijing.volces.com/api/v3",
            "env:GRIDCREW_M3_ARK_API_KEY",
            "ark-cn-lite-standard-reference-20261012-v1",
        ),
    )
    entries = tuple(
        CalibrationTask(
            task_id=calibration_identity(run, key),
            employee_release_id=uuid4(),
            target=ModelTargetDescriptor.model_validate(
                {
                    "target_key": key,
                    "provider_profile": profile,
                    "model": model,
                    "base_url": url,
                    "credential_ref": credential,
                    "price_version": price,
                    "credential_binding_id": binding,
                }
            ),
        )
        for key, profile, model, url, credential, price in descriptions[:targets]
    )
    return CalibrationPlan(
        run_id=run,
        tenant_id=tenant_id or uuid4(),
        organization_id=uuid4(),
        workspace_id=uuid4(),
        requester_principal_id=uuid4(),
        executor_principal_id=uuid4(),
        collector_principal_id=uuid4(),
        tasks=entries,
        created_at=now,
        expires_at=now + timedelta(minutes=30),
        reference_price_checksum=QWEN38_REFERENCE_PRICE_SNAPSHOT
        if successor
        else CALIBRATION_REFERENCE_PRICE_SHA256,
    )


def probe(value: CalibrationPlan, *, task: int = 0, number: int = 1) -> CalibrationProbe:
    entry = value.tasks[task]
    return CalibrationProbe(
        plan_checksum=value.checksum,
        run_id=value.run_id,
        tenant_id=value.tenant_id,
        task_id=entry.task_id,
        target_key=entry.target.target_key,
        number=number,
        deadline=datetime.now(UTC) + timedelta(seconds=60),
    )


def send(value: CalibrationPlan, *, task: int = 0, number: int = 1) -> CalibrationSend:
    import hashlib

    from gridcrew_model_gateway.calibration import encode_calibration_payload

    p = probe(value, task=task, number=number)
    return CalibrationSend(
        p,
        hashlib.sha256(encode_calibration_payload(value, p)).hexdigest(),
        str(calibration_identity(p.call_id, "input")),
        datetime.now(UTC),
        CalibrationNativeContext(
            "software", "software-owned-task", "software-run", "software-pack"
        ),
    )
