"""Application configuration."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings from environment variables."""

    app_name: str = "Payment Processor API"
    app_version: str = "0.1.0"

    # Database
    database_url: str = "sqlite:///./test.db"

    # Stripe
    stripe_api_key: str = ""
    stripe_webhook_secret: str = ""

    class Config:
        env_file = ".env"
        case_sensitive = False


settings = Settings()
