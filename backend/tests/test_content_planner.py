from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import content_planner
from app.deps import get_supabase


class Missing(Exception):
    status = "404"
    code = "not_found"


class FakeBucket:
    def __init__(self, files):
        self.files = files

    def download(self, path):
        if path not in self.files:
            raise Missing()
        return self.files[path]

    def upload(self, path, file, file_options):
        self.files[path] = file

    def list(self, folder, options):
        return [{"name": p.split("/", 1)[1]} for p in self.files if p.startswith(folder + "/")]

    def remove(self, paths):
        for p in paths:
            self.files.pop(p, None)


class FakeSupabase:
    def __init__(self):
        self.files = {}
        self.storage = self

    def from_(self, bucket):
        assert bucket == content_planner.BUCKET
        return FakeBucket(self.files)


CODE_HEADER = {"X-Planner-Code": "test-code"}


def make_client(monkeypatch):
    import hashlib

    monkeypatch.setattr(content_planner, "CODE_SHA256", hashlib.sha256(b"test-code").hexdigest())
    fake = FakeSupabase()
    app = FastAPI()
    app.include_router(content_planner.router)
    app.dependency_overrides[get_supabase] = lambda: fake
    return TestClient(app), fake


def card(card_id, **fields):
    return {"id": card_id, "status": "por-grabar", "title": card_id, **fields}


def test_a_wrong_code_reads_nothing(monkeypatch):
    client, _ = make_client(monkeypatch)
    assert client.get("/api/v1/content-planner").status_code == 401
    assert client.get("/api/v1/content-planner", headers={"X-Planner-Code": "nope"}).status_code == 401
    assert client.put("/api/v1/content-planner/cards/a", json=card("a")).status_code == 401


def test_a_new_board_is_empty_and_saved_cards_come_back(monkeypatch):
    client, _ = make_client(monkeypatch)
    assert client.get("/api/v1/content-planner", headers=CODE_HEADER).json() == {"cards": []}

    assert client.put("/api/v1/content-planner/cards/a", json=card("a", hook="Hola"), headers=CODE_HEADER).status_code == 200
    assert client.put("/api/v1/content-planner/cards/b", json=card("b"), headers=CODE_HEADER).status_code == 200
    moved = card("a", status="grabado", hook="Hola")
    assert client.put("/api/v1/content-planner/cards/a", json=moved, headers=CODE_HEADER).status_code == 200

    cards = {c["id"]: c for c in client.get("/api/v1/content-planner", headers=CODE_HEADER).json()["cards"]}
    assert set(cards) == {"a", "b"}
    assert cards["a"]["status"] == "grabado" and cards["a"]["hook"] == "Hola"


def test_a_deleted_card_is_gone_and_others_stay(monkeypatch):
    client, _ = make_client(monkeypatch)
    for cid in ("a", "b"):
        client.put(f"/api/v1/content-planner/cards/{cid}", json=card(cid), headers=CODE_HEADER)
    assert client.delete("/api/v1/content-planner/cards/a", headers=CODE_HEADER).status_code == 204
    ids = [c["id"] for c in client.get("/api/v1/content-planner", headers=CODE_HEADER).json()["cards"]]
    assert ids == ["b"]


def test_a_card_must_match_its_path_and_a_known_column(monkeypatch):
    client, _ = make_client(monkeypatch)
    assert client.put("/api/v1/content-planner/cards/a", json=card("b"), headers=CODE_HEADER).status_code == 400
    bad = card("a", status="archivado")
    assert client.put("/api/v1/content-planner/cards/a", json=bad, headers=CODE_HEADER).status_code == 422


def test_a_save_never_reads_the_board_so_simultaneous_saves_keep_every_card(monkeypatch):
    client, fake = make_client(monkeypatch)

    def no_reads(path):
        raise AssertionError("a save must not read other cards")

    monkeypatch.setattr(FakeBucket, "download", lambda self, path: no_reads(path))
    for cid in ("a", "b", "c"):
        assert client.put(f"/api/v1/content-planner/cards/{cid}", json=card(cid), headers=CODE_HEADER).status_code == 200
    assert sorted(fake.files) == ["cards/a.json", "cards/b.json", "cards/c.json"]


def test_the_notes_view_fields_come_back_as_saved(monkeypatch):
    client, _ = make_client(monkeypatch)
    full = card("a", tags=["Misterio", "Paradoja"], premise="P", trigger="T", editing="E", application="A", sources="S")
    assert client.put("/api/v1/content-planner/cards/a", json=full, headers=CODE_HEADER).status_code == 200
    saved = client.get("/api/v1/content-planner", headers=CODE_HEADER).json()["cards"][0]
    assert {k: saved[k] for k in ("tags", "premise", "trigger", "editing", "application", "sources")} == {
        "tags": ["Misterio", "Paradoja"], "premise": "P", "trigger": "T", "editing": "E", "application": "A", "sources": "S"}
