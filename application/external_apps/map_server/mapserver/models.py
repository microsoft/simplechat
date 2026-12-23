# models.py
"""Request bodies the map server accepts. Text is trimmed to its stored limits by validation.py."""

from typing import Annotated, Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateMapRequest(_Request):
    title: str = Field(max_length=1000)
    description: str = Field(default="", max_length=10000)
    basemap: str = Field(default="", max_length=64)
    first_phase_name: str = Field(default="", max_length=1000)
    first_phase_description: str = Field(default="", max_length=10000)
    conversation_id: str = Field(default="", max_length=128)


class UpdateMapRequest(_Request):
    title: Optional[str] = Field(default=None, max_length=1000)
    description: Optional[str] = Field(default=None, max_length=10000)
    basemap: Optional[str] = Field(default=None, max_length=64)


class LinkConversationRequest(_Request):
    conversation_id: str = Field(min_length=1, max_length=128)


class StartPhaseRequest(_Request):
    name: str = Field(max_length=1000)
    description: str = Field(default="", max_length=10000)
    color: str = Field(default="", max_length=64)


class UpdatePhaseRequest(_Request):
    name: Optional[str] = Field(default=None, max_length=1000)
    description: Optional[str] = Field(default=None, max_length=10000)
    color: Optional[str] = Field(default=None, max_length=64)


class AddFeaturesRequest(_Request):
    features: List[Dict[str, Any]] = Field(min_length=1, max_length=200)
    phase_id: str = Field(default="", max_length=8)
    on_duplicate: Literal["skip", "update"] = "skip"


class UpdateFeatureRequest(_Request):
    changes: Dict[str, Any]
    expected_revision: Optional[int] = Field(default=None, ge=1)
    phase_id: str = Field(default="", max_length=8)


class RetractFeatureRequest(_Request):
    reason: str = Field(max_length=10000)
    phase_id: str = Field(default="", max_length=8)


class AddLayerRequest(_Request):
    # map_layer_contract.py checks the layer itself, field by field.
    layer: Dict[str, Any]


class UpdateLayerRequest(_Request):
    changes: Dict[str, Any]
    expected_revision: Optional[int] = Field(default=None, ge=1)


class RemoveLayerRequest(_Request):
    reason: str = Field(max_length=10000)


class ApplyOperationsRequest(_Request):
    # map_operations.py checks the list itself, operation by operation.
    operations: List[Any]
    note: str = Field(default="", max_length=10000)
    origin: Literal["", "ask_ai"] = ""
    # The caller's own id for the request. Sent again, it finds the change it made instead of making another.
    request_id: str = Field(default="", pattern=r"^[A-Za-z0-9._:-]{0,128}$")


class RestoreMapRequest(_Request):
    to_version: int = Field(ge=1, le=10_000_000)


# --- Lookups. These limits hold whatever SimpleChat sends. ---

Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Moment = Annotated[str, Field(max_length=40, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(Z|[+-]\d{2}:\d{2})$")]
AvoidOption = Literal[
    "limitedAccessHighways", "tollRoads", "ferries", "tunnels", "borderCrossings", "lowEmissionZones", "unpavedRoads",
]


class PointRequest(_Request):
    longitude: Longitude
    latitude: Latitude


class GeocodeRequest(_Request):
    query: str = Field(min_length=1, max_length=300)
    limit: int = Field(default=5, ge=1, le=20)
    longitude: Optional[Longitude] = None
    latitude: Optional[Latitude] = None


class SearchRequest(PointRequest):
    query: str = Field(min_length=1, max_length=300)
    radius_m: int = Field(ge=1, le=50000)
    limit: int = Field(default=10, ge=1, le=25)


class RouteRequest(_Request):
    stops: List[Tuple[Longitude, Latitude]] = Field(min_length=2, max_length=25)
    mode: Literal["driving", "truck", "walking"] = "driving"
    avoid: List[AvoidOption] = Field(default_factory=list, max_length=7)
    depart_at: Optional[Moment] = None


class ReachableAreaRequest(PointRequest):
    mode: Literal["driving", "truck"] = "driving"
    seconds: Optional[int] = Field(default=None, ge=1, le=7200)
    meters: Optional[int] = Field(default=None, ge=1, le=200000)

    @model_validator(mode="after")
    def one_budget(self) -> "ReachableAreaRequest":
        if (self.seconds is None) == (self.meters is None):
            raise ValueError("Give either seconds or meters.")
        return self


class TimezoneRequest(PointRequest):
    at: Optional[Moment] = None
