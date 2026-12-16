"""TOTP codes already accepted, so each one works once.

A code is valid for its whole drift window, up to ninety seconds, so a code
read over a shoulder or relayed from a phishing page could be used again
inside it. Each acceptance is stored under a unique (user, step) index: the
second use of a step is a duplicate key, even when two requests race for it.
The rows expire once no window could still include them.
"""

from datetime import datetime
from typing import ClassVar

import pymongo
from beanie import Document, PydanticObjectId
from pydantic import Field
from pymongo import IndexModel

from app.models.user import utcnow


class UsedTotp(Document):
    """One time step whose code an account has already used."""

    user_id: PydanticObjectId
    step: int
    used_at: datetime = Field(default_factory=utcnow)

    class Settings:
        name = "used_totp"
        indexes: ClassVar = [
            IndexModel([("user_id", pymongo.ASCENDING), ("step", pymongo.ASCENDING)],
                       unique=True),
            IndexModel([("used_at", pymongo.ASCENDING)], expireAfterSeconds=300),
        ]
