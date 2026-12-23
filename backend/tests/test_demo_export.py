"""The public demo is exactly what the pipeline and the API produce.

The demo is static (scripts/export_demo.py): the app's answers for six
synthetic reports, saved with the frontend so the demo opens without a server.
Saved answers can drift from the code that made them. This rebuilds them and
fails if the committed copies differ, so a change to the pipeline either
updates the demo in the same commit or fails here.
"""

import os

import export_demo
import pytest

from app.config import settings


# Opted out of the suite's stub for the model stage, and the key removed: the
# demo is what a deployment without a model key produces, so whatever the
# first five stages cannot settle waits for a person.
@pytest.mark.live_llm
async def test_the_demo_is_what_the_pipeline_produces(client, monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", None)
    files = await export_demo.build(client)

    if os.environ.get("UPDATE_DEMO"):
        export_demo.write(files)
    stale = export_demo.stale(files)
    assert not stale, f"the demo is out of date: {stale}. Run python scripts/export_demo.py"

