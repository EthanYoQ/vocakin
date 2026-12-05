import pytest
from fastapi.testclient import TestClient

from vocakin.app import create_app
from vocakin.config import Settings

PARENT = ("mom", "parent-pass")
# 测试走真实时钟，深夜跑测试时默认的深夜时段会拦下开聊；深夜时段的测试自己打开并注入时钟
CHILD = {"nickname": "Kiki", "grade": "4", "username": "kiki", "password": "kiki-pass", "quiet_on": False}


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(secret_key="test-secret-key-123456", admin_username=PARENT[0],
                    admin_password=PARENT[1], data_dir=tmp_path, cookie_secure=False)


@pytest.fixture
def app(settings):
    return create_app(settings)


def login(app, username: str, password: str) -> TestClient:
    client = TestClient(app)
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return client


@pytest.fixture
def parent_client(app) -> TestClient:
    return login(app, *PARENT)


@pytest.fixture
def child_id(parent_client) -> int:
    r = parent_client.post("/api/children", json=CHILD)
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.fixture
def child_client(app, child_id) -> TestClient:
    return login(app, CHILD["username"], CHILD["password"])
