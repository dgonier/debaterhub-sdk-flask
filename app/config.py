"""App configuration loaded from environment variables."""

import os

from dotenv import load_dotenv

load_dotenv()


class Settings:
    livekit_url: str = os.environ.get("LIVEKIT_URL", "")
    livekit_api_key: str = os.environ.get("LIVEKIT_API_KEY", "")
    livekit_api_secret: str = os.environ.get("LIVEKIT_API_SECRET", "")
    debate_agent_name: str = os.environ.get("DEBATE_AGENT_NAME", "human-debate")
    warmup_url: str = os.environ.get("WARMUP_URL", "")


settings = Settings()
