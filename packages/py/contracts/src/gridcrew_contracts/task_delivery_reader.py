"""Current bounded delivery reader; immutable historical wire modules stay unchanged."""

from typing import Annotated

from pydantic import Field, TypeAdapter

from gridcrew_contracts.task_delivery import TaskAgentDeliveryDocument
from gridcrew_contracts.task_delivery_v2 import TaskAgentDeliveryDocumentV2
from gridcrew_contracts.task_delivery_v3 import TaskAgentDeliveryDocumentV3
from gridcrew_contracts.task_delivery_v4 import TaskAgentDeliveryDocumentV4
from gridcrew_contracts.task_delivery_v5 import TaskAgentDeliveryDocumentV5

type DeliveryDocument = (
    TaskAgentDeliveryDocument
    | TaskAgentDeliveryDocumentV2
    | TaskAgentDeliveryDocumentV3
    | TaskAgentDeliveryDocumentV4
    | TaskAgentDeliveryDocumentV5
)
_DOCUMENTS: TypeAdapter[DeliveryDocument] = TypeAdapter(
    Annotated[DeliveryDocument, Field(discriminator="profile")]
)


def parse_task_delivery(raw: bytes) -> DeliveryDocument:
    return _DOCUMENTS.validate_json(raw, strict=True)
