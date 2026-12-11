from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

# Fixed business rules. MAX_SEATS is also enforced by a database trigger.
MAX_SEATS_PER_ORDER = 8


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SC_", env_file=REPO_ROOT / ".env", extra="ignore")

    env: str = "development"
    database_url: str = "postgresql+psycopg://sinema:sinema@localhost:5435/sinema"
    hold_minutes: int = 8
    payment_hard_limit_minutes: int = 10
    sales_close_after_start_minutes: int = 15
    rate_limits: bool = True
    admin_session_hours: int = 12
    personal_data_days: int = 30  # wipe name, phone and email this long after the screening

    # Secrets: development defaults only; startup refuses them outside development.
    secret_key: str = "dev-only-secret-key-change-me"
    callback_secret: str = "dev-only-callback-secret"

    # Payments
    payment_provider: str = "mock"  # mock | daraja
    public_base_url: str = "http://localhost:8100"  # Daraja needs a public HTTPS URL here (a tunnel)
    web_base_url: str = "http://localhost:3130"  # links in emails (ticket page)
    # Other sites allowed to make admin changes, comma-separated. Empty means only web_base_url.
    # In development the local production build that the end-to-end tests use is also allowed.
    admin_extra_origins: str = ""

    def admin_origins(self) -> set[str]:
        extra = {o.strip().rstrip("/") for o in self.admin_extra_origins.split(",") if o.strip()}
        if self.env == "development":
            extra.add("http://localhost:3131")
        return {self.web_base_url.rstrip("/")} | extra
    max_payment_attempts: int = 3
    mock_auto_callback: bool = True  # mock provider POSTs its callback by itself (dev); tests turn it off
    mock_callback_delay_s: float = 4.0

    # Daraja sandbox (never production keys in this project)
    daraja_base_url: str = "https://sandbox.safaricom.co.ke"
    daraja_consumer_key: str = ""
    daraja_consumer_secret: str = ""
    daraja_shortcode: str = "174379"
    daraja_passkey: str = ""
    daraja_timeout_s: float = 20.0

    def check(self) -> None:
        if self.env != "development":
            if self.secret_key.startswith("dev-only") or self.callback_secret.startswith("dev-only"):
                raise RuntimeError("Set SC_SECRET_KEY and SC_CALLBACK_SECRET outside development")
            if self.payment_provider == "mock":
                raise RuntimeError("The mock payment provider is for development only")
        if self.payment_provider == "daraja" and not self.public_base_url.startswith("https://"):
            # Daraja refuses any CallBackURL that isn't public HTTPS (400.002.02, seen in the sandbox).
            raise RuntimeError("SC_PAYMENT_PROVIDER=daraja needs SC_PUBLIC_BASE_URL to be a public https:// address (a tunnel)")
        if "api.safaricom.co.ke" in self.daraja_base_url:
            raise RuntimeError("This demo must never use the Daraja production API")


settings = Settings()
