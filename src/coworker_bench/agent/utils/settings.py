from functools import cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # Hard ceiling; the agent's own `timeout` config normally ends the run first.
    AGENT_TIMEOUT_SECONDS: int = 22 * 60 * 60 + 30 * 60

    # Coworker runs set these so the coordinator can read each run's logs.jsonl.
    FILE_LOGGING: bool = False
    FILE_LOG_PATH: str | None = None

    LITELLM_PROXY_API_BASE: str | None = None
    LITELLM_PROXY_API_KEY: str | None = None


@cache
def get_settings() -> Settings:
    return Settings()
