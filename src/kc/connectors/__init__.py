from functools import lru_cache

from kc.config import get_settings
from kc.connectors.base import SourceConnector


@lru_cache
def get_connector() -> SourceConnector:
    s = get_settings()
    if s.source_mode == "google":
        from kc.connectors.drive import GoogleWorkspaceConnector

        return GoogleWorkspaceConnector()
    from kc.connectors.fixtures import FixtureConnector

    return FixtureConnector(s.fixtures_dir)
