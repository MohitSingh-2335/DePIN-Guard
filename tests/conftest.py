import os
import sys
import pytest

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
BACKEND_DIR = os.path.join(ROOT_DIR, "backend")
AI_DIR = os.path.join(ROOT_DIR, "ai-service")

for path in (ROOT_DIR, BACKEND_DIR, AI_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)

# Isolate unit tests from root .env secrets and live production databases
os.environ["APP_ENV"] = "dev"
os.environ["ALLOW_PUBLIC_SIGNUP"] = "true"
os.environ["DEPIN_API_KEY"] = "test-depin-api-key-0123456789abcdef"
os.environ["JWT_SECRET_KEY"] = "test-jwt-secret-key-0123456789abcdef"
os.environ["AUTONOMOUS_FEEDER"] = "false"
os.environ["MONGODB_URI"] = "mongodb://127.0.0.1:29999/depin_test_offline"
os.environ["FABRIC_GATEWAY_URL"] = ""
os.environ["CORS_ALLOWED_ORIGINS"] = ""
os.environ["CORS_ALLOWED_ORIGIN_REGEX"] = ""
os.environ["MANUFACTURER_PRIVATE_KEY"] = ""
os.environ["MANUFACTURER_PUBLIC_KEY"] = ""
os.environ["MAINTENANCE_PRIVATE_KEY"] = ""
os.environ["MAINTENANCE_PUBLIC_KEY"] = ""
os.environ["ORG2_DATABASE_URL"] = ""


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    import main as backend_main

    with TestClient(backend_main.app) as test_client:
        yield test_client
