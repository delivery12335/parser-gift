from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8-sig",
        extra="ignore",
        env_ignore_empty=True,
        validate_assignment=True,
    )
    telegram_api_id: int = 0
    telegram_api_hash: SecretStr = SecretStr("")
    bot_token: SecretStr = SecretStr("")
    admin_ids: str = ""
    allowed_ids: str = ""
    database_url: str = "sqlite+aiosqlite:///./data/gifts.db"
    session_path: str = "./data/telegram"
    log_level: str = "INFO"
    mock_mode: bool = True
    interval: int = Field(60, ge=10, le=3600)
    catalog_seconds: int = Field(3600, ge=60)
    request_gap: float = Field(2, ge=0.5)
    page_limit: int = Field(50, ge=1, le=100)
    pages: int = Field(2, ge=1, le=20)
    keep_days: int = Field(30, ge=1)
    queue_limit: int = Field(1000, ge=1)

    @property
    def offline(self):
        return self.mock_mode and not self.bot_token.get_secret_value()

    @property
    def admins(self):
        return {1} if self.offline else ids(self.admin_ids)

    @property
    def users(self):
        return self.admins | ids(self.allowed_ids)

    @property
    def url(self):
        if self.mock_mode:
            return "sqlite+aiosqlite:///./data/" + ("demo.db" if self.offline else "demo-bot.db")
        return self.database_url

    def check(self):
        if not self.offline and (not self.admins or not self.bot_token.get_secret_value()):
            raise ValueError("BOT_TOKEN и ADMIN_IDS обязательны")
        if not self.mock_mode and (
            not self.telegram_api_id or not self.telegram_api_hash.get_secret_value()
        ):
            raise ValueError("Укажите TELEGRAM_API_ID и TELEGRAM_API_HASH")


def ids(s):
    return {int(x) for x in s.split(",") if x.strip() and int(x) > 0}
