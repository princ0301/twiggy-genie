"""Pydantic request and response types shared by API adapters."""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictFloat, StrictInt, field_validator, model_validator

DIETS = {"veg", "jain", "eggetarian", "nonveg"}
ALLERGENS = {"dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"}
CITIES = {"Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"}
CITY_STATES = {
    "Bengaluru": "Karnataka",
    "Mumbai": "Maharashtra",
    "Pune": "Maharashtra",
    "Delhi": "Delhi",
    "Hyderabad": "Telangana",
    "Chennai": "Tamil Nadu",
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AgentIntent(StrictModel):
    """Provider output accepted by the trusted Genie orchestration layer.

    Optional values are explicit ``null``/empty values in the provider schema;
    this prevents a model from smuggling an undocumented action or constraint.
    """

    operation: Literal[
        "search",
        "add",
        "set_quantity",
        "remove",
        "replace",
        "checkout",
        "place",
        "decline",
        "track",
        "cancel",
        "clarify",
        "budget_override",
        "constraint_revision",
        "order",
    ] = "clarify"
    quantity: StrictInt | None = Field(default=None, ge=1, le=99)
    quantity_operation: Literal["set", "add", "remove"] | None = None
    query: str | None = Field(default=None, max_length=160)
    dish_reference: str | None = Field(default=None, max_length=160)
    restaurant_reference: str | None = Field(default=None, max_length=160)
    cuisine: str | None = Field(default=None, max_length=80)
    city: str | None = Field(default=None, max_length=80)
    # How many suggestions to show; never a cart quantity.
    recommendation_count: StrictInt | None = Field(default=None, ge=1, le=99)
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    allergens: list[str] = Field(default_factory=list)
    budget: StrictInt | None = Field(default=None, ge=0)
    budget_inclusive: bool = False
    max_eta_minutes: StrictInt | None = Field(default=None, ge=1)
    min_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    spicy: bool = False
    less_spicy: bool = False
    # Set from the user's wording, never requested from the provider.
    more_spicy: bool = False
    explicit_constraint_revision: bool = False
    soft_preferences: list[str] = Field(default_factory=list, max_length=8)
    unresolved_fields: list[str] = Field(default_factory=list, max_length=8)
    evidence: list[str] = Field(default_factory=list, max_length=16)
    usual: bool = False
    browse_only: bool = False

    @field_validator("allergens")
    @classmethod
    def valid_agent_allergens(cls, value: list[str]) -> list[str]:
        normalized = [item.lower().strip().replace(" ", "_").removesuffix("s") for item in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("allergen exclusions must not contain duplicates")
        unknown = set(normalized) - ALLERGENS
        if unknown:
            raise ValueError(f"unsupported allergen: {sorted(unknown)[0]}")
        return normalized

    @model_validator(mode="after")
    def consistent_agent_intent(self) -> AgentIntent:
        if self.operation in {"set_quantity", "add", "remove", "replace"} and self.quantity_operation is None:
            if self.operation == "set_quantity":
                object.__setattr__(self, "quantity_operation", "set")
            elif self.operation == "add":
                object.__setattr__(self, "quantity_operation", "add")
            elif self.operation == "remove":
                object.__setattr__(self, "quantity_operation", "remove")
        if self.min_spice is not None and self.max_spice is not None and self.min_spice > self.max_spice:
            raise ValueError("minimum spice cannot exceed maximum spice")
        # "Make it less spicy" compares with the cart, which the agent resolves.
        if self.operation == "replace" and not (
            self.dish_reference or self.query or self.less_spicy or self.more_spicy
        ):
            raise ValueError("replacement needs a source or target reference")
        return self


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
    # Legacy clients may still submit address_text/lat/lng. The web UI uses the
    # structured fields below and the service derives city-level coordinates.
    address_text: str | None = Field(default=None, min_length=1, max_length=500)
    city: str
    recipient_name: str | None = Field(default=None, min_length=1, max_length=120)
    mobile_number: str | None = Field(default=None, min_length=7, max_length=15)
    house_flat_number: str | None = Field(default=None, min_length=1, max_length=80)
    building_society_name: str | None = Field(default=None, min_length=1, max_length=160)
    street_locality: str | None = Field(default=None, min_length=1, max_length=200)
    landmark: str | None = Field(default=None, max_length=160)
    state: str | None = Field(default=None, min_length=1, max_length=80)
    postal_code: str | None = Field(default=None, min_length=6, max_length=6)
    lat: StrictFloat | None = Field(default=None, ge=-90, le=90)
    lng: StrictFloat | None = Field(default=None, ge=-180, le=180)

    @field_validator("city")
    @classmethod
    def valid_city(cls, value: str) -> str:
        if value not in CITIES:
            raise ValueError("city must be one of the supported delivery cities")
        return value

    @field_validator("mobile_number")
    @classmethod
    def valid_mobile(cls, value: str | None) -> str | None:
        if value is not None and not value.isdigit():
            raise ValueError("mobile number must contain digits only")
        return value

    @field_validator("postal_code")
    @classmethod
    def valid_postal_code(cls, value: str | None) -> str | None:
        if value is not None and (not value.isdigit() or len(value) != 6):
            raise ValueError("PIN code must contain exactly six digits")
        return value

    @model_validator(mode="after")
    def valid_city_state(self) -> AddressCreate:
        if self.state is not None and CITY_STATES.get(self.city) != self.state:
            raise ValueError("state must match the supported delivery city")
        return self


class AddressUpdate(AddressCreate):
    expected_version: StrictInt = Field(ge=1)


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
    estimate_precision: Literal["city_approximate"] = "city_approximate"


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


class Constraints(StrictModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] | None = None
    exclude_allergens: list[str] = Field(default_factory=list)
    max_total: StrictInt | None = Field(default=None, ge=0)
    min_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_eta_minutes: StrictInt | None = Field(default=None, ge=1)

    @field_validator("exclude_allergens")
    @classmethod
    def valid_exclusions(cls, value: list[str]) -> list[str]:
        normalized = [item.lower().strip() for item in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("allergen exclusions must not contain duplicates")
        unknown = set(normalized) - ALLERGENS
        if unknown:
            raise ValueError(f"unsupported allergen: {sorted(unknown)[0]}")
        return normalized


class Filters(Constraints):
    # FastAPI's query dependency builder does not resolve an inherited
    # ``default_factory`` reliably on the current Pydantic release.  Keep an
    # explicit immutable-looking empty default here; Pydantic copies mutable
    # defaults per instance.
    exclude_allergens: list[str] = []
    city: str | None = None
    cuisine: str | None = None
    query: str | None = None
    min_rating: StrictFloat | None = Field(default=None, ge=0, le=5)
    max_price: StrictInt | None = Field(default=None, ge=0)
    open_only: bool = True
    limit: StrictInt = Field(default=25, ge=1, le=100)
    offset: StrictInt = Field(default=0, ge=0)


class RestaurantView(StrictModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    price_band: int
    is_open: bool
    open_hours: str
    min_price: int | None = None
    eta_minutes: int | None = None


class DishView(StrictModel):
    id: str
    restaurant_id: str
    name: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    allergens: list[str]
    spice_level: int
    price: int
    prep_minutes: int
    rating: float
    eta_minutes: int | None = None


class Page(StrictModel):
    items: list[object]
    next_offset: int | None = None


class CartItemInput(StrictModel):
    dish_id: str
    # Preserve omission for remove/replace semantics. Add and set default to 1
    # in the commerce service without conflating explicit quantity=1.
    quantity: StrictInt | None = Field(default=None, ge=1, le=99)
    operation: Literal["add", "set", "remove", "replace"] = "add"
    replacement_dish_id: str | None = None
    expected_version: StrictInt | None = Field(default=None, ge=1)
    request_id: str | None = Field(default=None, min_length=1, max_length=128)
    constraints: Constraints | None = None

    @model_validator(mode="after")
    def require_set_quantity(self) -> CartItemInput:
        if self.operation == "set" and self.quantity is None:
            raise ValueError("quantity is required for operation=set")
        return self


class CartResetRequest(StrictModel):
    expected_version: StrictInt = Field(ge=1)


class CartLine(StrictModel):
    dish_id: str
    name: str
    quantity: int
    unit_price: int
    line_total: int
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    allergens: list[str]
    spice_level: int


class AppliedConstraints(StrictModel):
    diet: Literal["veg", "jain", "eggetarian", "nonveg"]
    excluded_allergens: list[str]
    effective_limit: int | None
    max_eta_minutes: int | None
    min_spice: int | None
    max_spice: int | None


class Violation(StrictModel):
    code: str
    dish_ids: list[str] = Field(default_factory=list)


class CartView(StrictModel):
    cart_id: UUID
    version: int
    restaurant_id: str | None
    items: list[CartLine]
    total: int
    currency: Literal["INR"] = "INR"
    eta_minutes: int | None
    constraints: Constraints
    applied: AppliedConstraints
    violations: list[Violation]


class PreviewView(StrictModel):
    confirmation_id: str
    expires_at: str
    cart: CartView
    address_label: str
    requires_extra_confirmation: bool


class PreviewRequest(StrictModel):
    expected_version: StrictInt | None = Field(default=None, ge=1)
    constraints: Constraints | None = None


class PlaceOrderRequest(StrictModel):
    confirmation_id: str
    high_value_ack: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=128)


class ChatTurnRequest(StrictModel):
    conversation_id: UUID | None = None
    text: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(min_length=1, max_length=128)


class GenieApprovalRequest(StrictModel):
    stage: Literal["normal", "high"] = "normal"


class GenieApprovalCommitRequest(StrictModel):
    stage: Literal["normal", "high"] = "normal"
    action_nonce: str = Field(min_length=16, max_length=256)


class GenieRevisionCommitRequest(StrictModel):
    """The browser must authorize the exact proposal it displayed."""

    action_nonce: str = Field(min_length=16, max_length=256)
    expected_version: StrictInt = Field(ge=1)
    purpose: Literal["default_override", "constraint_revision"]
    proposal: dict[str, Any]


class SearchDishesRequest(StrictModel):
    quantity: StrictInt = Field(default=1, ge=1, le=99)
    filters: Filters = Field(default_factory=Filters)
    replacing_dish_id: str | None = None
    cursor: str | None = None


class ConstraintChallengeRequest(StrictModel):
    expected_version: StrictInt = Field(ge=1)
    patch: Constraints


class ConstraintRevisionRequest(StrictModel):
    expected_version: StrictInt = Field(ge=1)
    patch: Constraints
    action_nonce: str


class BudgetOverrideChallengeRequest(StrictModel):
    expected_version: StrictInt = Field(ge=1)
    new_default_limit: StrictInt = Field(ge=0)


class BudgetOverrideRequest(BudgetOverrideChallengeRequest):
    action_nonce: str


class ConfirmationActionRequest(StrictModel):
    confirmation_id: str
    stage: Literal["normal", "high"] = "normal"
    action_nonce: str


class ConfirmationChallengeRequest(StrictModel):
    confirmation_id: str
    stage: Literal["normal", "high"] = "normal"


class OrderEventView(StrictModel):
    seq: int
    status: Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]
    at: str


class OrderView(StrictModel):
    order_id: UUID
    restaurant_id: str
    items: list[CartLine]
    total: int
    currency: Literal["INR"] = "INR"
    status: Literal["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"]
    eta_minutes: int
    events: list[OrderEventView]
