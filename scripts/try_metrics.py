from fastapi import FastAPI
from fastapi.testclient import TestClient
from ff_observability.metrics import MetricsMiddleware, make_metrics_router

app = FastAPI()
app.add_middleware(MetricsMiddleware, service="demo")
app.include_router(make_metrics_router())


@app.get("/ping")
async def ping():
    return {"ok": True}


client = TestClient(app)
client.get("/ping")
client.get("/ping")

for line in client.get("/metrics").text.splitlines():
    if line.startswith("ff_http_requests_total"):
        print(line)