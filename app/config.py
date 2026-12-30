from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # API keys
    anthropic_api_key: str = ""
    newsapi_key: str = ""
    pinecone_api_key: str = ""
    pinecone_env: str = ""
    eia_api_key: str = ""
    usda_fas_api_key: str = ""
    # SEC asks automated clients to identify themselves; sent in the User-Agent
    sec_contact_email: str = ""

    # Telegram
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Pinecone
    pinecone_index_name: str = "morning-brief"
    similarity_threshold: float = 0.85
    memory_ttl_days: int = 7

    # Local history (SQLite file and saved filings); the VPS holds the permanent copy
    data_dir: str = "data"
    # Where this app is reachable; the brief links to its references page here
    public_url: str = "https://morning-brief-agent.fly.dev"

    # Pipeline
    max_retries: int = 2
    max_brief_bullets: int = 8
    relevance_threshold: float = 0.4

    # Models
    scoring_model: str = "claude-haiku-5-5"
    synthesis_model: str = "claude-sonnet-5-6"


settings = Settings()
