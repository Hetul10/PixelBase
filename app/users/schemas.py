from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator


class UserCreate(BaseModel):
    email: EmailStr
    username: str = Field(min_length=3, max_length=30, pattern=r"^[a-zA-Z0-9_.]+$")
    password: str = Field(min_length=8, max_length=128)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    username: str
    bio: str | None
    avatar_url: str | None
    created_at: datetime


class ProfileStatsRead(BaseModel):
    post_count: int = 0
    follower_count: int = 0
    following_count: int = 0


class ProfileUpdate(BaseModel):
    username: str | None = Field(default=None, min_length=3, max_length=30, pattern=r"^[a-zA-Z0-9_.]+$")
    bio: str | None = Field(default=None, max_length=150)

    @model_validator(mode="after")
    def require_a_profile_field(self):
        if not self.model_fields_set:
            raise ValueError("At least one profile field is required")
        if "username" in self.model_fields_set and self.username is None:
            raise ValueError("Username cannot be null")
        return self


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    refresh_token: str


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)
