from dataclasses import dataclass


@dataclass(frozen=True, eq=True)
class IaParamsDto:
    api_key: str
    model: str = "gemini-2.5-flash"
