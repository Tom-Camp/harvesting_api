from enum import StrEnum

from pydantic import BaseModel

from app.schemas.validators import RequiredName, RequiredText


class FeedbackType(StrEnum):
    bug = "bug"
    enhancement = "enhancement"


class FeedbackCreate(BaseModel):
    type: FeedbackType
    title: RequiredName
    description: RequiredText


class FeedbackResponse(BaseModel):
    issue_url: str
