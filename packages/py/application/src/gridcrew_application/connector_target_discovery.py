"""Safe authoring enumeration over the same target catalog used by environment admission."""

from gridcrew_domain.assembly import AssetScope

from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog


class DiscoverableConnectorTargets(ConnectorTargetCatalog):
    """Retain references to the same frozen entries; no separate configuration authority."""

    def __init__(self, entries: tuple[ConnectorTarget, ...]) -> None:
        super().__init__(entries)
        self._declared = tuple(entries)

    def scoped_entries(self, scope: AssetScope) -> tuple[ConnectorTarget, ...]:
        return tuple(
            sorted(
                (entry for entry in self._declared if self.get(scope, entry.target_key) is entry),
                key=lambda entry: entry.target_key,
            )
        )
