from pathlib import Path

import pytest

from scripts.m1_backup_restore import (
    BackupError,
    _postgres_client_command,
    create_backup,
)


def test_postgres_client_command_keeps_password_out_of_arguments(tmp_path: Path) -> None:
    command, environment = _postgres_client_command(
        database_url="postgresql://backup_user:sensitive-value@127.0.0.1:5432/gridcrew_test",
        tool="pg_dump",
        archive_directory=tmp_path,
        archive_name="gridcrew.dump",
        docker_network=None,
    )

    assert "sensitive-value" not in " ".join(command)
    assert environment["PGPASSWORD"] == "sensitive-value"
    assert "host.docker.internal" in command
    assert "--no-owner" in command
    assert "--no-privileges" in command


@pytest.mark.asyncio
async def test_backup_refuses_to_start_without_explicit_write_stop(tmp_path: Path) -> None:
    with pytest.raises(BackupError, match="writes-stopped"):
        await create_backup(
            output=tmp_path / "backup",
            environment_id="source",
            writes_stopped=False,
            docker_network=None,
        )
