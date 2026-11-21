from fastapi import FastAPI
from fastapi.testclient import TestClient

from ff_observability.health import make_health_router


async def good():
    pass


async def bad():
    raise RuntimeError("database is down")


healthy = FastAPI()
healthy.include_router(make_health_router({"database": good}))
client = TestClient(healthy)
print("live :", client.get("/health/live").json())
r = client.get("/health/ready")
print("ready:", r.status_code, r.json())

broken = FastAPI()
broken.include_router(make_health_router({"database": bad}))
r = TestClient(broken).get("/health/ready")
print("broken:", r.status_code, r.json())