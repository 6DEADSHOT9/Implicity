import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from implicity_api.app import create_app
from implicity_api.models.metadata import METADATA
from implicity_api.persistence import create_store
from sqlalchemy import create_engine, inspect
from test_chat_api import FakeAgent

ALL_ON = {"memory": True, "deleted_drafts": True, "state_inference": True}


def make_app(tmp_path, memory_store=None):
    bind = create_engine(f"sqlite:///{tmp_path / 'consent.db'}")
    for metadata in METADATA.values():
        metadata.create_all(bind)
    return create_app(
        chat_agent=FakeAgent(),
        app_store_override=create_store("app", bind),
        consent_store_override=memory_store or create_store("memory", bind),
    )


def test_consent_is_unanswered_until_a_put_succeeds(tmp_path):
    with TestClient(make_app(tmp_path)) as client:
        assert client.get("/consent").status_code == 404


def test_a_second_browser_reads_what_the_first_saved(tmp_path):
    app = make_app(tmp_path)
    choices = {"memory": True, "deleted_drafts": False, "state_inference": True}
    with TestClient(app) as first:
        assert first.put("/consent", json=choices).status_code == 200
    with TestClient(app) as second:
        assert second.get("/consent").json() == choices
    # Changing a choice later replaces the one answer, it does not add another.
    with TestClient(app) as third:
        third.put("/consent", json=ALL_ON)
        assert third.get("/consent").json() == ALL_ON


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"memory": True},
        {**ALL_ON, "extra": True},
        {**ALL_ON, "memory": "yes"},
        {**ALL_ON, "memory": 1},
        [True, True, True],
    ],
)
def test_only_exactly_the_three_choices_are_accepted(tmp_path, body):
    with TestClient(make_app(tmp_path)) as client:
        assert client.put("/consent", json=body).status_code == 422
        assert client.get("/consent").status_code == 404


def test_a_failed_save_leaves_consent_unanswered_and_can_be_retried(tmp_path):
    bind = create_engine(f"sqlite:///{tmp_path / 'consent.db'}")
    real = create_store("memory", bind)

    class FailsOnce:
        failed = False

        def __getattr__(self, name):
            return getattr(real, name)

        def put(self, row):
            if not self.failed:
                self.failed = True
                raise OSError("disk full")
            return real.put(row)

    with TestClient(
        make_app(tmp_path, FailsOnce()), raise_server_exceptions=False
    ) as client:
        assert client.put("/consent", json=ALL_ON).status_code == 500
        assert client.get("/consent").status_code == 404
        assert client.put("/consent", json=ALL_ON).status_code == 200
        assert client.get("/consent").json() == ALL_ON


def test_the_memory_module_owns_the_consent_table():
    assert "consent" in METADATA["memory"].tables
    assert all("consent" not in m.tables for k, m in METADATA.items() if k != "memory")


def test_the_migration_creates_the_consent_table(tmp_path, monkeypatch):
    database = tmp_path / "migration.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    config = Config("api/alembic.ini")
    command.upgrade(config, "head")
    command.check(config)
    engine = create_engine(f"sqlite:///{database}")
    assert "consent" in inspect(engine).get_table_names()
    engine.dispose()


def test_consent_has_one_shared_schema_with_the_three_required_booleans():
    import json
    from importlib.resources import files

    from implicity_contracts.generated import Consent

    schema = json.loads(
        files("implicity_contracts").joinpath("schema.json").read_text()
    )["$defs"]["Consent"]
    assert sorted(schema["required"]) == sorted(ALL_ON)
    assert schema["additionalProperties"] is False
    assert all(schema["properties"][name] == {"type": "boolean"} for name in ALL_ON)
    # The generated binding is what the memory module checks bodies with.
    assert Consent.model_validate(ALL_ON).model_dump() == ALL_ON


def test_bodies_are_checked_against_the_shared_schema_through_the_public_api(
    tmp_path,
):
    import json
    from importlib.resources import files

    from jsonschema import Draft202012Validator

    schema = json.loads(
        files("implicity_contracts").joinpath("schema.json").read_text()
    )
    check = Draft202012Validator({"$defs": schema["$defs"], "$ref": "#/$defs/Consent"})
    bodies = [
        ALL_ON,
        {"memory": False, "deleted_drafts": False, "state_inference": False},
        {"memory": True},
        {**ALL_ON, "extra": True},
        {**ALL_ON, "memory": None},
        {**ALL_ON, "state_inference": "true"},
    ]
    with TestClient(make_app(tmp_path)) as client:
        for body in bodies:
            accepted = client.put("/consent", json=body).status_code == 200
            assert accepted == check.is_valid(body), body
        # What the API returns is itself a valid Consent.
        assert check.is_valid(client.get("/consent").json())
