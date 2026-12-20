"""Setup jobs: local-only tests for database, installation and OAuth client imports."""

import json
import os
import sqlite3
from pathlib import Path

import pytest

from backend.application.context import AppContext
from backend.application.errors import NotFound, ValidationFailed
from backend.application import setup
from backend.infrastructure.database import load_migrations, migrate, status
from backend.integrations.google import MAX_CLIENT_FILE_BYTES


def context_for(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("POLYSPAN_HOME", str(home))
    monkeypatch.setenv("POLYSPAN_ENV_FILE", str(home / ".env"))
    monkeypatch.delenv("TRACKING_DB_PATH", raising=False)
    monkeypatch.delenv("GOOGLE_CREDENTIALS_FILE", raising=False)
    return AppContext.load()


def client_json(client_id="desktop-client.apps.googleusercontent.com"):
    return json.dumps({
        "installed": {
            "client_id": client_id,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    })


def test_prepare_database_creates_and_upgrades_with_backup(tmp_path, monkeypatch):
    ctx = context_for(tmp_path, monkeypatch)
    progress = []
    fresh = setup.prepare_database(ctx, progress=progress.append)
    assert fresh["from_version"] == 0
    assert fresh["to_version"] == len(load_migrations())
    assert fresh["applied"] == [f"{m.version:04d}_{m.name}" for m in load_migrations()]
    assert fresh["backup_path"] is None
    assert status(ctx.db_path)["current"] == len(load_migrations())
    assert progress[0]["stage"] == "preparing database"
    assert progress[-1]["stage"] == "database ready"

    old_db = str(tmp_path / "old.db")
    migrate(old_db, load_migrations()[:-1])
    monkeypatch.setenv("TRACKING_DB_PATH", old_db)
    old_ctx = AppContext.load()
    upgraded = setup.prepare_database(old_ctx)
    assert upgraded["from_version"] == len(load_migrations()) - 1
    assert upgraded["to_version"] == len(load_migrations())
    assert upgraded["backup_path"] and os.path.isfile(upgraded["backup_path"])
    assert ".bak-v" in upgraded["backup_path"]


def test_import_client_validates_identical_and_preserves_previous_file(tmp_path, monkeypatch):
    ctx = context_for(tmp_path, monkeypatch)
    source = tmp_path / "client.json"
    source.write_text(client_json(), encoding="utf-8")

    imported = setup.import_client(ctx, str(source))
    assert imported == {"imported": True, "unchanged": False, "backup_path": None}
    destination = Path(ctx.credentials_file)
    assert destination.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")

    unchanged = setup.import_client(ctx, str(source))
    assert unchanged == {"imported": True, "unchanged": True, "backup_path": None}

    previous = destination.read_text(encoding="utf-8")
    source.write_text(client_json("replacement.apps.googleusercontent.com"), encoding="utf-8")
    replaced = setup.import_client(ctx, str(source))
    assert replaced["imported"] and not replaced["unchanged"]
    assert replaced["backup_path"] and Path(replaced["backup_path"]).read_text(encoding="utf-8") == previous
    assert destination.read_text(encoding="utf-8") == source.read_text(encoding="utf-8")


def test_import_client_rejects_missing_invalid_and_oversized_sources(tmp_path, monkeypatch):
    ctx = context_for(tmp_path, monkeypatch)
    with pytest.raises(NotFound):
        setup.import_client(ctx, str(tmp_path / "missing.json"))

    invalid = tmp_path / "invalid.json"
    invalid.write_text('{"web":{"client_id":"not-a-desktop-client"}}', encoding="utf-8")
    with pytest.raises(ValidationFailed, match="not a usable OAuth client file"):
        setup.import_client(ctx, str(invalid))

    oversized = tmp_path / "oversized.json"
    oversized.write_text(" " * (MAX_CLIENT_FILE_BYTES + 1), encoding="utf-8")
    with pytest.raises(ValidationFailed, match="too large"):
        setup.import_client(ctx, str(oversized))
    assert not Path(ctx.credentials_file).exists()


def test_import_installation_is_copy_only_excludes_env_and_upgrades_database(tmp_path, monkeypatch):
    ctx = context_for(tmp_path, monkeypatch)
    source = tmp_path / "old-installation"
    (source / "data").mkdir(parents=True)
    (source / "logs").mkdir()
    (source / "templates").mkdir()
    (source / "assets").mkdir()
    (source / "credentials.json").write_text(client_json(), encoding="utf-8")
    (source / "token.json").write_text('{"refresh_token":"do-not-log"}', encoding="utf-8")
    (source / "tab_mapping.json").write_text('{"sheet":"old"}', encoding="utf-8")
    (source / "logs" / "tracking.json").write_text('{"events":[]}', encoding="utf-8")
    (source / "templates" / "welcome.txt").write_text("Hello {{ name }}", encoding="utf-8")
    (source / "templates" / "welcome_subject.txt").write_text("Welcome", encoding="utf-8")
    (source / "assets" / "resume.pdf").write_bytes(b"%PDF-test")
    (source / ".env").write_text("DRY_RUN=false\nENABLE_EMAIL_SENDING=true\n", encoding="utf-8")
    source_db = str(source / "data" / "tracking.db")
    migrate(source_db, load_migrations()[:-1])
    source_db_before = Path(source_db).read_bytes()

    # Existing files are skipped, while a prepared-but-empty database is kept aside.
    existing_template = Path(ctx.templates_dir) / "welcome.txt"
    existing_template.parent.mkdir(parents=True, exist_ok=True)
    existing_template.write_text("Keep the current template", encoding="utf-8")
    Path(ctx.db_path).parent.mkdir(parents=True, exist_ok=True)
    migrate(ctx.db_path)

    progress = []
    result = setup.import_installation(ctx, str(source), progress=progress.append)

    assert "credentials.json" in result["copied"]
    assert "token.json" in result["copied"]
    assert "tab_mapping.json" in result["copied"]
    assert "logs/tracking.json" in result["copied"]
    assert "assets/resume.pdf" in result["copied"]
    assert "data/tracking.db" in result["copied"]
    assert {"item": "templates/welcome.txt", "reason": "already exists in the home"} in result["skipped"]
    assert existing_template.read_text(encoding="utf-8") == "Keep the current template"
    assert not Path(ctx.env_file).exists()
    assert any(".env file was NOT copied" in note for note in result["notes"])
    assert status(ctx.db_path)["current"] == len(load_migrations())
    assert any(".empty-before-import-" in name for name in os.listdir(Path(ctx.db_path).parent))
    assert any(".bak-v" in note for note in result["notes"])
    assert source_db and Path(source_db).read_bytes() == source_db_before
    assert (source / ".env").is_file()  # original remains untouched
    assert "do-not-log" not in json.dumps(result)
    stages = [item["stage"] for item in progress]
    assert "copying configuration files" in stages
    assert "copying the database" in stages
    assert "upgrading the copied database" in stages
    assert "database ready" in stages


def test_import_installation_rejects_missing_or_current_home(tmp_path, monkeypatch):
    ctx = context_for(tmp_path, monkeypatch)
    with pytest.raises(NotFound):
        setup.import_installation(ctx, str(tmp_path / "missing-folder"))
    with pytest.raises(ValidationFailed, match="already the Polyspan home"):
        setup.import_installation(ctx, ctx.home)
