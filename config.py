"""Application configuration for TravelGo.

Loads settings from environment variables (and optionally a local `.env` file).
AWS authentication uses boto3's default credential provider chain (such as an
EC2 IAM role in production). No AWS access keys or secret keys are stored here.
"""

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Load variables from `.env` if present (useful for local development).
load_dotenv(BASE_DIR / ".env")


def _as_bool(value: str | None, default: bool = False) -> bool:
    """Convert a string environment variable into a boolean."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


class Config:
    """Central Flask and AWS configuration."""

    # Flask core settings
    SECRET_KEY = os.environ.get("SECRET_KEY", "travelgo-dev-secret-change-in-production")
    DEBUG = _as_bool(os.environ.get("FLASK_DEBUG"), default=True)
    HOST = os.environ.get("HOST", "127.0.0.1")
    PORT = int(os.environ.get("PORT", "5000"))

    # Cookie security defaults
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _as_bool(os.environ.get("SESSION_COOKIE_SECURE"), default=False)

    # Toggle between local JSON storage (before AWS setup) and Amazon DynamoDB.
    USE_AWS = _as_bool(os.environ.get("USE_AWS"), default=False)

    # Local runtime data store (clearly separated from static sample catalog data)
    LOCAL_DATA_DIR = BASE_DIR / "local_data"
    LOCAL_DATA_FILE = LOCAL_DATA_DIR / "travelgo_local_store.json"

    # AWS region and resource identifiers (credentials come from IAM Role / boto3 chain)
    AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
    DYNAMODB_USERS_TABLE = os.environ.get("DYNAMODB_USERS_TABLE", "TravelGo_Users")
    DYNAMODB_BOOKINGS_TABLE = os.environ.get("DYNAMODB_BOOKINGS_TABLE", "TravelGo_Bookings")
    DYNAMODB_HISTORY_TABLE = os.environ.get("DYNAMODB_HISTORY_TABLE", "TravelGo_BookingHistory")

    # Amazon SNS configuration for confirmation and cancellation emails
    SNS_ENABLED = _as_bool(os.environ.get("SNS_ENABLED"), default=False)
    SNS_TOPIC_ARN = os.environ.get("SNS_TOPIC_ARN", "").strip()

    # Currency display symbol
    CURRENCY_SYMBOL = os.environ.get("CURRENCY_SYMBOL", "₹")

    # Maximum seats/rooms allowed per single booking
    MAX_BUS_SEATS_PER_BOOKING = 6
    MAX_PASSENGERS_PER_BOOKING = 6
    MAX_HOTEL_ROOMS_PER_BOOKING = 4
