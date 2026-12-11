from pydantic import BaseModel, Field
from typing import Optional


class InvestigationCreate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    query: str = Field(min_length=3, max_length=200)
    seed_url: Optional[str] = Field(default=None, max_length=2000)
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=5000)


class InvestigationUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    query: Optional[str] = Field(default=None, min_length=3, max_length=200)
    seed_url: Optional[str] = Field(default=None, max_length=2000)
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    notes: Optional[str] = Field(default=None, max_length=5000)
    status: Optional[str] = Field(default=None, pattern=r"^(draft|collecting|active|paused|completed|failed)$")

