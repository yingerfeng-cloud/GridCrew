from gridcrew_config import Settings
from gridcrew_persistence import create_database_engine
from pydantic import SecretStr


def test_database_engine_hides_password() -> None:
    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://gridcrew:top-secret@localhost/gridcrew"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
    )

    engine = create_database_engine(settings)

    assert "top-secret" not in str(engine.url)
