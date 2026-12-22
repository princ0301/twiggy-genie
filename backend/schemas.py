"""Pydantic request and response types shared by API adapters."""

from __future__ import annotations

import math
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictFloat, StrictInt, field_validator

DIETS = {"veg", "jain", "eggetarian", "nonveg"}
ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
CITIES = {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ProfileInput(StrictModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str] = Field(default_factory=list)
    city: str
    budget: StrictInt | None = Field(default=None, ge=0, le=2_000_000_000)

    @field_validator("city")
    @classmethod
    def valid_city(cls, value: str) -> str:
        if value not in CITIES:
            raise ValueError("city must be one of the supported delivery cities")
        return value

    @field_validator("allergens")
    @classmethod
    def valid_allergens(cls, value: list[str]) -> list[str]:
        normalized = [item.lower().strip() for item in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("allergens must not contain duplicates")
        unknown = set(normalized) - ALLERGENS
        if unknown:
            raise ValueError(f"unsupported allergen: {sorted(unknown)[0]}")
        return normalized


class SignupRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=256)
    profile: ProfileInput


class LoginRequest(StrictModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class TokenResponse(StrictModel):
    token: str


class ProfilePatch(StrictModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    allergens: list[str] | None = None
    city: str | None = None
    budget: StrictInt | None = Field(default=None, ge=0, le=2_000_000_000)
    clear_budget: bool = False
    expected_version: int = Field(ge=1)

    @field_validator("city")
    @classmethod
    def valid_city(cls, value: str | None) -> str | None:
        if value is not None and value not in CITIES:
            raise ValueError("city must be one of the supported delivery cities")
        return value

    @field_validator("allergens")
    @classmethod
    def valid_allergens(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return value
        normalized = [item.lower().strip() for item in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("allergens must not contain duplicates")
        unknown = set(normalized) - ALLERGENS
        if unknown:
            raise ValueError(f"unsupported allergen: {sorted(unknown)[0]}")
        return normalized


class AddressCreate(StrictModel):
    label: str = Field(min_length=1, max_length=80)
    address_text: str = Field(min_length=1, max_length=500)
    city: str
    lat: StrictFloat = Field(ge=-90, le=90)
    lng: StrictFloat = Field(ge=-180, le=180)

    @field_validator("city")
    @classmethod
    def valid_city(cls, value: str) -> str:
        if value not in CITIES:
            raise ValueError("city must be one of the supported delivery cities")
        return value

    @field_validator("lat", "lng")
    @classmethod
    def finite_coordinate(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("coordinates must be finite")
        return value


class AddressSelectionRequest(StrictModel):
    address_id: UUID
    expected_version: StrictInt = Field(ge=1)


class MCPTokenRequest(StrictModel):
    channel: Literal["external", "genie"] = "external"


class CleanupRequest(StrictModel):
    dry_run: bool = True


class AddressView(AddressCreate):
    id: UUID
    version: int
    source: Literal["user", "eval_fixture"]
    active: bool


class ProfileView(StrictModel):
    user_id: UUID
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    allergens: list[str]
    city: str
    budget: int | None
    version: int
    address_id: UUID | None


class AddressList(StrictModel):
    items: list[AddressView]


class HealthResponse(StrictModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unavailable"] | None = None
    version: str


class ErrorBody(StrictModel):
    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)


class ProblemResponse(StrictModel):
    error: ErrorBody
