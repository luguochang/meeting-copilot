from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr


class AsrSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    l2_correction_enabled: bool = True
    l3_normalize_enabled: bool = True


class SuggestionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    pi_coach_enabled: bool = True
    window_seconds: int = Field(default=20, ge=1, le=3_600)
    cooldown_minutes: int = Field(default=5, ge=0, le=1_440)
    confidence_threshold: float = Field(default=0.7, ge=0.0, le=1.0)


class BudgetSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_limit_cny: float = Field(default=10.0, ge=0.0)
    daily_limit_cny: float = Field(default=50.0, ge=0.0)
    l3_value_policy: Literal["always", "when_needed", "never"] = "when_needed"


class SettingsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asr: AsrSettings = Field(default_factory=AsrSettings)
    suggestions: SuggestionSettings = Field(default_factory=SuggestionSettings)
    budget: BudgetSettings = Field(default_factory=BudgetSettings)


class FeatureSwitchPatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool


class DesktopProviderConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str = Field(min_length=8, max_length=2_048)
    api_key: SecretStr
    model: str = Field(min_length=1, max_length=128)
    realtime_model: str | None = Field(default=None, min_length=1, max_length=128)
    realtime_model_source: (
        Literal[
            "runtime_realtime_model",
            "general_model_fallback",
        ]
        | None
    ) = None
    correction_model: str | None = Field(default=None, min_length=1, max_length=128)
    correction_model_source: (
        Literal[
            "runtime_correction_model",
            "general_model_fallback",
        ]
        | None
    ) = None
    api_style: Literal["chat_completions", "responses"] = "chat_completions"
    provider_label: str = Field(
        default="openai_compatible_gateway",
        min_length=1,
        max_length=128,
    )


class WebProviderConfigRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    realtime_coach_enabled: bool | None = Field(default=None, strict=True)

    base_url: str = Field(min_length=8, max_length=2_048)
    api_key: SecretStr | None = None
    model: str = Field(min_length=1, max_length=128)
    realtime_model: str | None = Field(default=None, min_length=1, max_length=128)
    correction_model: str | None = Field(default=None, min_length=1, max_length=128)
    api_style: Literal["chat_completions", "responses"] = "chat_completions"
    provider_label: str = Field(
        default="openai_compatible_gateway",
        min_length=1,
        max_length=128,
    )
