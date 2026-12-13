from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_SECRET_KEY: str = "dev-local-secret-key"
    APP_BASE_URL: str = "http://localhost:8080"
    DATABASE_ASYNC_URL: str
    DATABASE_SYNC_URL: str
    REDIS_URL: str

    S3_ENDPOINT_URL: str
    S3_ACCESS_KEY: str
    S3_SECRET_KEY: str
    S3_BUCKET: str = "docuchat"
    S3_REGION: str = "us-east-1"

    LLM_PROVIDER: str = "openai"
    OPENAI_BASE_URL: str = ""
    OPENAI_API_KEY: str = ""
    ANTHROPIC_API_KEY: str = ""
    STRONG_LLM_MODEL: str = "gemini-2.5-flash"
    FAST_LLM_MODEL: str = "gemini-2.5-flash"
    EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIM: int = 1536

    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""

    RELEVANCE_THRESHOLD: float = 0.32
    MAX_FILE_SIZE_MB: int = 50
    DAILY_MESSAGE_LIMIT_FREE: int = 50
    STORAGE_LIMIT_MB_FREE: int = 250


settings = Settings()