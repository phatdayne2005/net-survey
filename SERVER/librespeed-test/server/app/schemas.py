from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, UUID4, field_validator, model_validator

PositiveMetric = Annotated[float, Field(gt=0, le=100000, strict=True, allow_inf_nan=False)]
NetworkType = Literal["unknown", "wifi", "4g", "5g", "ethernet"]
Platform = Literal["ios", "android", "desktop", "other"]
Browser = Literal["safari", "chrome", "firefox", "edge", "other"]


class TestConfiguration(BaseModel):
    """Parameters requested by the page; browser-specific engine adjustments are not inferred."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_default=True)
    test_order: Literal["P_D_U"] = "P_D_U"
    count_ping: int = Field(default=10, ge=3, le=100, strict=True)
    time_dl_max: float = Field(default=15, ge=1, le=60, strict=True)
    time_ul_max: float = Field(default=15, ge=1, le=60, strict=True)
    time_dlGraceTime: float = Field(default=1.5, ge=0, le=10, strict=True)
    time_ulGraceTime: float = Field(default=3, ge=0, le=10, strict=True)
    time_auto: bool = Field(default=True, strict=True)
    enable_quirks: bool = Field(default=True, strict=True)
    overheadCompensationFactor: float = Field(default=1.06, ge=0.9, le=1.2, strict=True)


class MeasurementInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    measurement_id: UUID4
    download_mbps: PositiveMetric
    upload_mbps: PositiveMetric
    ping_ms: PositiveMetric
    jitter_ms: float = Field(ge=0, le=100000, strict=True, allow_inf_nan=False)
    started_at: AwareDatetime
    ended_at: AwareDatetime
    duration_ms: int = Field(gt=0, le=300000, strict=True)
    network_type: NetworkType = "unknown"
    device_platform: Platform = "other"
    browser_family: Browser = "other"
    requested_config: TestConfiguration = Field(default_factory=TestConfiguration)

    @field_validator("started_at", "ended_at")
    @classmethod
    def utc_timestamp(cls, value: datetime):
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def ordered_timestamps(self):
        if self.ended_at < self.started_at:
            raise ValueError("ended_at must not precede started_at")
        return self


class DisplayResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    measurement_id: UUID
    download_mbps: PositiveMetric
    upload_mbps: PositiveMetric
    ping_ms: PositiveMetric
    jitter_ms: float = Field(ge=0, le=100000, strict=True, allow_inf_nan=False)
