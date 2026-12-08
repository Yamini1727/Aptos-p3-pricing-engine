import os

from fastapi import FastAPI

app = FastAPI(title="Aptos P3 pricing engine")
REPLICA = os.environ.get("REPLICA_NAME", "local")


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "replica": REPLICA, "active_version": None}
