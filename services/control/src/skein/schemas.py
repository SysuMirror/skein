"""API request bodies reject unknown fields instead of ignoring them."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    """Base for every request body: unknown fields are rejected with 422 instead of ignored."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
