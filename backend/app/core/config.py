from typing import List, Optional
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field
import os
from pathlib import Path

# Base directory for backend
BASE_DIR = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    """Application configuration settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # General app settings
    APP_NAME: str = "VTU Faculty Workload & Timetable Management System"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: str = "development"
    DEBUG: bool = True
    SERVERLESS_MODE: Optional[bool] = None
    PORT: int = 8001
    HOST: str = "127.0.0.1"

    # CORS settings
    CORS_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://[::1]:5173",
        "http://localhost:3000",
    ]

    # Firebase Admin SDK Configuration
    FIREBASE_CREDENTIALS_JSON: Optional[str] = Field(
        default=None,
        description="Complete Firebase service account JSON string (preferred for serverless/Vercel production)",
    )
    FIREBASE_CREDENTIALS_PATH: Optional[str] = Field(
        default=None,
        description="Path to serviceAccountKey.json relative to backend directory or absolute",
    )
    FIREBASE_PROJECT_ID: Optional[str] = Field(
        default=None,
        description="Firebase project ID from Firebase Console",
    )

    # Optional Gemini AI API key & model configuration
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-2.5-flash"
    GEMINI_TIMEOUT_SECONDS: float = 8.0

    # Security: Dev auth bypass is strictly disabled by default and only functional in development
    ENABLE_DEV_AUTH_BYPASS: bool = False

    # Redis Cache Configuration
    REDIS_ENABLED: bool = True
    REDIS_URL: str = "redis://127.0.0.1:6379/0"
    REDIS_DEFAULT_TTL: int = 300
    REDIS_SOCKET_TIMEOUT: float = 1.5
    REDIS_MAX_CONNECTIONS: int = 50
    GENERATION_LOCK_TTL_SECONDS: int = 180
    CACHE_KEY_VERSION: str = "v1"

    # Cache TTL Configuration (in seconds, dataset-specific)
    CACHE_TTL_DEPARTMENTS: int = 1800          # 30 minutes (master)
    CACHE_TTL_SECTIONS: int = 900              # 15 minutes (master)
    CACHE_TTL_FACULTY: int = 300               # 5 minutes
    CACHE_TTL_SUBJECTS: int = 600              # 10 minutes
    CACHE_TTL_ROOMS: int = 600                 # 10 minutes
    CACHE_TTL_LABS: int = 600                  # 10 minutes
    CACHE_TTL_PREFERENCES: int = 120           # 2 minutes
    CACHE_TTL_WORKLOAD: int = 120              # 2 minutes
    CACHE_TTL_TIMETABLE_FINAL: int = 300       # 5 minutes
    CACHE_TTL_TIMETABLE_DRAFT: int = 30        # 30 seconds
    CACHE_TTL_DEAN_VERIFICATION: int = 180     # 3 minutes
    CACHE_TTL_UTILIZATION: int = 180           # 3 minutes
    CACHE_TTL_USER_PROFILE: int = 60           # 1 minute (auth burst deduplication)

    @property
    def is_production(self) -> bool:
        """Returns True when running in a production environment."""
        return self.ENVIRONMENT.strip().lower() in {"production", "prod"}

    @property
    def is_serverless(self) -> bool:
        """Returns True when running in Vercel or another stateless serverless runtime."""
        if self.SERVERLESS_MODE is not None:
            return bool(self.SERVERLESS_MODE)
        import os
        return bool(os.getenv("VERCEL") == "1" or os.getenv("VERCEL_ENV"))

    @property
    def is_dev_auth_allowed(self) -> bool:
        """
        Dev tokens and offline auth fallbacks are strictly forbidden in production,
        even if DEBUG=True was accidentally left enabled.
        """
        return not self.is_production and self.DEBUG

    @property
    def resolved_firebase_credentials_path(self) -> Optional[Path]:
        """Resolves the credentials file path safely."""
        if not self.FIREBASE_CREDENTIALS_PATH:
            return None

        candidate = Path(self.FIREBASE_CREDENTIALS_PATH)
        if candidate.is_absolute():
            return candidate if candidate.exists() else None

        # Try relative to BASE_DIR
        relative_path = BASE_DIR / candidate
        if relative_path.exists():
            return relative_path

        return None


settings = Settings()
