from __future__ import annotations

import logging

from flask import Flask, jsonify

from .ingestion_config import Settings
from .ingestion_pipeline import IngestionPipeline


logging.basicConfig(level=logging.INFO)
app = Flask(__name__)
_pipeline: IngestionPipeline | None = None


def _get_pipeline() -> IngestionPipeline:
    global _pipeline
    if _pipeline is None:
        _pipeline = IngestionPipeline(Settings.from_env())
    return _pipeline


@app.get("/healthz")
def healthz():
    return jsonify({"status": "ok"})


@app.post("/run")
def run_ingestion():
    return jsonify(_get_pipeline().run())

