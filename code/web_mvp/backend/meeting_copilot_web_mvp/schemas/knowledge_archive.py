"""Explicit archive action. Approval switches accept JSON booleans only."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool


class ArchiveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    project_id: str = Field(min_length=1, max_length=200)
    document_kind: Literal["minutes", "decisions", "action_items", "risks", "transcript"] = "minutes"
    accept_ai_draft_as_final: StrictBool = True
    confirm_available: StrictBool = True
    trigger_summary: StrictBool = True
    trigger_reconcile: StrictBool = False
