"""API request bodies reject unknown fields instead of ignoring them."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class StrictModel(BaseModel):
    """Base for every request body.

    Pydantic ignores unknown fields by default, which turned a connector's field-name
    mistake into silent data loss. Request bodies now reject them with 422; alias choices
    still map accepted alternative names to their field.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
