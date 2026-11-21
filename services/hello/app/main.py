import logging

from fastapi import FastAPI
from ff_observability.observability import setup_observability

from app.settings import settings

log = logging.getLogger("hello")

app = FastAPI(title="hello")
setup_observability(app, settings.service_name, settings.log_level)


@app.get("/hello")
async def hello():
    log.info("hello_called")
    return {"message": "hello"}