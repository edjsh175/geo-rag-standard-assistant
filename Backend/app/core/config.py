"""
GeoAI application settings.
Use environment variables in production.
"""

from pathlib import Path
from typing import List, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SCHEMA_VECTOR_DIMENSION: int = 2048


class Settings(BaseSettings):
    APP_NAME: str = "GeoAI 空间规划智能检索与可视化系统"
    APP_VERSION: str = "1.0.0"
    DEBUG: bool = False

    HOST: str = "0.0.0.0"
    PORT: int = 8000

    CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://localhost:8080",
        "http://localhost:3000",
        "http://127.0.0.1:5173",
        "http://127.0.0.1:8080",
        "http://127.0.0.1:3000",
    ]

    DATABASE_URL: str = "postgresql+asyncpg://geoai:geoai_dev_password@localhost:5432/geoai_db"
    MYSQL_URL: str = "mysql+aiomysql://geoai_mysql:geoai_dev_password@localhost:3306/geoai_knowledge"
    REDIS_URL: str = "redis://localhost:6379/0"

    VECTOR_DB_TYPE: str = "pgvector"
    PG_VECTOR_DIMENSION: int = 2048

    LLM_PROVIDER: str = "deepseek"
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_BASE_URL: Optional[str] = None
    OPENAI_MODEL: str = "gpt-4-turbo-preview"
    OPENAI_PROXY: Optional[str] = None
    EMBEDDING_MODEL: str = "embedding-3"
    EMBEDDING_PROVIDER: Optional[str] = None
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_EMBEDDING_MODEL: str = "qwen3-embedding:4b-q4_K_M"
    OLLAMA_EMBEDDING_DIMENSIONS: int = 2048

    ZHIPU_API_KEY: Optional[str] = None
    ZHIPU_MODEL: str = "glm-4"

    DEEPSEEK_API_KEY: Optional[str] = None
    DEEPSEEK_MODEL: str = "deepseek-flash"
    DEEPSEEK_PROXY: Optional[str] = None
    LLM_REASONING_MODEL: Optional[str] = None

    SIMILARITY_THRESHOLD: float = 0.35
    TOP_K_RESULTS: int = 10
    RAG_MAX_CHUNKS_PER_DOC: int = 2

    RERANKER_TYPE: str = "local"
    RERANKER_BASE_URL: Optional[str] = None
    RERANKER_TIMEOUT_SECONDS: float = 10.0
    RERANKER_MODEL_NAME: str = ""

    SPATIAL_SEARCH_RADIUS: float = 5000.0
    COORDINATE_SYSTEM: str = "EPSG:4326"

    MINIO_URL: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "minioadmin"
    MINIO_SECRET_KEY: str = ""
    MINIO_BUCKET: str = "geoai-assets"
    MINIO_SECURE: bool = False
    MINIO_PRESIGNED_UPLOAD_EXPIRES_SECONDS: int = 300
    PUBLIC_API_BASE_URL: Optional[str] = None

    UPLOAD_DIR: Path = Path("uploads")
    MAX_UPLOAD_SIZE: int = 100 * 1024 * 1024
    DOCUMENT_UPLOAD_ENABLED: bool = False
    CELERY_BROKER_URL: Optional[str] = None
    CELERY_RESULT_BACKEND: Optional[str] = None
    DOCUMENT_CHUNK_SIZE: int = 500
    DOCUMENT_CHUNK_OVERLAP: int = 50
    DOCUMENT_EMBED_BATCH_SIZE: int = 32
    DOCUMENT_INDEX_MAX_RETRIES: int = 3

    SECRET_KEY: str = "dev-only-secret-key-set-SECRET_KEY-in-env"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    ADMIN_USERNAME: Optional[str] = None
    ADMIN_PASSWORD: Optional[str] = None
    ADMIN_PASSWORD_HASH: Optional[str] = None
    AUTH_COOKIE_NAME: str = "geoai_session"
    AUTH_COOKIE_SECURE: bool = True
    AUTH_COOKIE_SAMESITE: str = "lax"
    SYSTEM_API_KEY: Optional[str] = None
    SYSTEM_CLEAR_CACHE_CONFIRM_VALUE: str = "clear-cache"
    TRUST_PROXY_HEADERS: bool = False
    TRUSTED_PROXIES: List[str] = ["127.0.0.1", "::1"]
    PUBLIC_DEMO_ENABLED: bool = True
    DEMO_DAILY_AI_QUOTA_PER_VISITOR: int = 10
    DEMO_DAILY_AI_QUOTA_PER_IP: int = 30
    DEMO_GLOBAL_DAILY_AI_QUOTA: int = 300
    DEMO_QUOTA_TIMEZONE: str = "Asia/Shanghai"
    DEMO_CONTACT_TEXT: str = "演示额度已用完，请联系项目作者获取更多体验额度。"

    LOG_LEVEL: str = "INFO"
    LOG_FILE: Optional[Path] = Path("logs/geoai.log")

    @field_validator("PG_VECTOR_DIMENSION")
    @classmethod
    def validate_pg_vector_dimension(cls, v: int) -> int:
        if v != SCHEMA_VECTOR_DIMENSION:
            raise ValueError(
                f"PG_VECTOR_DIMENSION must be {SCHEMA_VECTOR_DIMENSION} "
                f"(database schema invariant in policy_chunks and document_chunks tables, got {v})"
            )
        return v

    @field_validator("OLLAMA_EMBEDDING_DIMENSIONS")
    @classmethod
    def validate_ollama_embedding_dimensions(cls, v: int) -> int:
        if v != SCHEMA_VECTOR_DIMENSION:
            raise ValueError(
                f"OLLAMA_EMBEDDING_DIMENSIONS must be {SCHEMA_VECTOR_DIMENSION} "
                f"(database schema invariant in policy_chunks and document_chunks tables, got {v})"
            )
        return v

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )


def validate_embedding_dimension_invariants(cfg: Settings | None = None) -> None:
    """Validate that PG_VECTOR_DIMENSION and OLLAMA_EMBEDDING_DIMENSIONS satisfy the schema invariant (2048)."""
    current = cfg or settings
    if current.PG_VECTOR_DIMENSION != SCHEMA_VECTOR_DIMENSION:
        raise ValueError(
            f"PG_VECTOR_DIMENSION must be {SCHEMA_VECTOR_DIMENSION} "
            f"(database schema invariant in policy_chunks and document_chunks tables, got {current.PG_VECTOR_DIMENSION})"
        )
    if current.OLLAMA_EMBEDDING_DIMENSIONS != SCHEMA_VECTOR_DIMENSION:
        raise ValueError(
            f"OLLAMA_EMBEDDING_DIMENSIONS must be {SCHEMA_VECTOR_DIMENSION} "
            f"(database schema invariant in policy_chunks and document_chunks tables, got {current.OLLAMA_EMBEDDING_DIMENSIONS})"
        )


def validate_cors_configuration(cfg: Settings | None = None) -> None:
    """Validate CORS configuration invariants.

    In production (DEBUG=False), CORS_ORIGINS must not contain wildcard '*'
    nor local development loopback addresses (localhost/127.0.0.1/0.0.0.0).
    """
    current = cfg or settings
    if current.DEBUG:
        return

    if "*" in current.CORS_ORIGINS:
        raise RuntimeError(
            "CORS_ORIGINS cannot contain wildcard '*' when allow_credentials=True in production (DEBUG=False)."
        )

    for origin in current.CORS_ORIGINS:
        origin_clean = origin.strip().lower()
        if any(
            origin_clean.startswith(prefix)
            for prefix in ("http://localhost", "https://localhost", "http://127.0.0.1", "https://127.0.0.1", "http://0.0.0.0", "https://0.0.0.0")
        ):
            raise RuntimeError(
                f"CORS_ORIGINS contains insecure development loopback origin '{origin}' while DEBUG=False. "
                "Please configure explicit production origins via CORS_ORIGINS environment variable."
            )


settings = Settings()
