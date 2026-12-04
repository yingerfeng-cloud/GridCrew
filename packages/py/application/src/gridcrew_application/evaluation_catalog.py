"""Hash-pinned packaged S0 corpus; no user supplied answers or live-run claims."""

import hashlib
from importlib.resources import files

from gridcrew_contracts.evaluation import SyntheticDataset

PRESET_CHECKSUM = "3e9535e9ba90c441078b6b7a6d62dc49b28e09640938f3e624887b0cd832e54e"


def evaluation_preset() -> SyntheticDataset:
    raw = (
        files("gridcrew_application")
        .joinpath("evaluation_resources/synthetic_dataset_v1.json")
        .read_bytes()
    )
    if len(raw) != 118802 or hashlib.sha256(raw).hexdigest() != PRESET_CHECKSUM:
        raise ValueError("packaged evaluation preset does not match its approved source")
    return SyntheticDataset.model_validate_json(raw)
