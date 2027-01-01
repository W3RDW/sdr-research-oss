"""Named pages under /files must not be read as a recording id."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from starlette.routing import Match

from app.database import get_db
from app.models import FrequencyBookmark
from app.routers import files


def test_bookmarks_can_be_added_listed_and_removed():
    engine = create_engine("sqlite://", poolclass=StaticPool,
                           connect_args={"check_same_thread": False})
    FrequencyBookmark.__table__.create(engine)
    app = FastAPI()
    app.include_router(files.router, prefix="/files")
    with Session(engine) as db:
        app.dependency_overrides[get_db] = lambda: db
        client = TestClient(app)
        assert client.get("/files/bookmarks").json() == {"items": []}
        made = client.post("/files/bookmarks", json={"frequency_hz": 146520000, "label": "Calling"})
        assert made.status_code == 201
        assert [b["label"] for b in client.get("/files/bookmarks").json()["items"]] == ["Calling"]
        assert client.delete(f"/files/bookmarks/{made.json()['id']}").status_code == 200
        assert client.get("/files/bookmarks").json() == {"items": []}
    engine.dispose()


def test_export_zip_is_not_read_as_an_id():
    scope = {"type": "http", "method": "GET", "path": "/export-zip", "root_path": "", "headers": []}
    first = next(r for r in files.router.routes if r.matches(scope)[0] is Match.FULL)
    assert first.name == "export_zip"
