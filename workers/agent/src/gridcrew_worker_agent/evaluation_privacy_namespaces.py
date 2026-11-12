"""Read metadata for the owned local M3 capture, without changing any namespace."""

from datetime import timedelta
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_contracts.runtime_namespace_directory import (
    RuntimeNamespaceDirectory,
    RuntimeNamespaceEntry,
)
from temporalio.api.workflowservice.v1 import ListNamespacesRequest
from temporalio.client import Client


async def native_namespace_directory(client: Client) -> RuntimeNamespaceDirectory:
    # 64 is a finite local acceptance profile. An incomplete response cannot
    # silently become an authoritative name set; normal Workers do not call this.
    response = await client.workflow_service.list_namespaces(
        ListNamespacesRequest(page_size=64), timeout=timedelta(seconds=10)
    )
    if response.next_page_token:
        raise InvalidMutation("Owned M3 namespace metadata exceeds its finite capture profile")
    directory = RuntimeNamespaceDirectory(
        entries=tuple(
            RuntimeNamespaceEntry(
                name=row.namespace_info.name, namespace_id=UUID(row.namespace_info.id)
            )
            for row in sorted(response.namespaces, key=lambda row: row.namespace_info.name)
        )
    )
    if client.namespace not in {entry.name for entry in directory.entries}:
        raise InvalidMutation("Native namespace metadata belongs to another client namespace")
    return directory
