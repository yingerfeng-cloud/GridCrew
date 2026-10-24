"""The frozen public reference snapshot; constructing a document grants no account access."""

import hashlib
import json
from datetime import datetime
from importlib.resources import files

from gridcrew_contracts.model_reference_prices import (
    REFERENCE_PRICE_SNAPSHOT,
    ModelReferencePriceDocument,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor


class FrozenPublicModelPrices:
    def __init__(self) -> None:
        raw = (
            files("gridcrew_model_gateway")
            .joinpath("data/m3_model_price_reference.json")
            .read_bytes()
        )
        if len(raw) != 4220 or hashlib.sha256(raw).hexdigest() != REFERENCE_PRICE_SNAPSHOT:
            raise ValueError("Frozen public reference price snapshot differs")
        self._raw = raw

    def quote(
        self,
        target: ModelTargetDescriptor,
        access_checksum: str,
        bound_at: datetime,
        expires_at: datetime,
    ) -> ModelReferencePriceDocument:
        document = json.loads(self._raw)
        matches = [
            q
            for q in document["quotes"]
            if (
                q["price_version"],
                q["provider_profile"],
                q["model"],
                q["region"],
                q["interface"],
                q["thinking"],
                q["input_modality"],
                q["output_modality"],
            )
            == (
                target.price_version,
                target.provider_profile,
                target.model,
                target.region,
                target.interface,
                target.thinking,
                target.modality,
                target.modality,
            )
        ]
        if len(matches) != 1:
            raise ValueError("Exact target has no frozen public reference price")
        selected = matches[0]
        return ModelReferencePriceDocument(
            target=target,
            access_evidence_checksum=access_checksum,
            bound_at=bound_at,
            expires_at=expires_at,
            input_tokens_upper_inclusive=selected["input_tokens_upper_inclusive"],
            input_cny_per_million=selected["input_cny_per_million"],
            output_cny_per_million=selected["output_cny_per_million"],
            source_url=selected["source_url"],
            model_source_url=selected["model_source_url"],
            source_method=selected["source_method"],
        )
