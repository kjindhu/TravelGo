"""Amazon DynamoDB data-access service for TravelGo.

Supports two cleanly separated storage backends:
1. Amazon DynamoDB (when `USE_AWS=true`):
   - Uses boto3's default AWS credential provider chain (attach an IAM Role to
     your Amazon EC2 instance — never hardcode AWS access keys or secret keys).
   - Uses three tables:
       * TravelGo_Users          (PK: email)
       * TravelGo_Bookings       (PK: user_email, SK: booking_id)
       * TravelGo_BookingHistory (PK: user_email, SK: event_key)
2. Local JSON file store (when `USE_AWS=false`):
   - Lets you test registration, login, bookings, seat locking, history, and
     cancellations immediately before creating any AWS resources.
   - Stored in `local_data/travelgo_local_store.json` (gitignored and kept
     completely separate from static catalog data in `data/sample_data.py`).
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

# boto3 is imported lazily when USE_AWS=true so local demo testing works even
# before AWS packages are configured. `boto3` is included in requirements.txt.
try:
    import boto3
    from boto3.dynamodb.conditions import Attr, Key
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:  # pragma: no cover - only triggered when boto3 isn't installed
    boto3 = None
    Attr = None
    Key = None
    BotoCoreError = Exception
    ClientError = Exception

logger = logging.getLogger(__name__)


def utc_now_iso() -> str:
    """Return current UTC timestamp as an ISO-8601 string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _to_dynamodb(value: Any) -> Any:
    """Recursively convert floats to Decimal because DynamoDB rejects floats."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _to_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_dynamodb(item) for item in value]
    return value


def _from_dynamodb(value: Any) -> Any:
    """Recursively convert DynamoDB Decimal values back to int or float."""
    if isinstance(value, Decimal):
        if value % 1 == 0:
            return int(value)
        return float(value)
    if isinstance(value, dict):
        return {k: _from_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamodb(item) for item in value]
    return value


class DataStoreError(Exception):
    """Raised when a DynamoDB or local store operation fails."""


class DynamoDBService:
    """Unified repository for users, bookings, and booking history."""

    def __init__(self, config) -> None:
        self.use_aws: bool = bool(config.USE_AWS)
        self.aws_region: str = config.AWS_REGION
        self.users_table_name: str = config.DYNAMODB_USERS_TABLE
        self.bookings_table_name: str = config.DYNAMODB_BOOKINGS_TABLE
        self.history_table_name: str = config.DYNAMODB_HISTORY_TABLE
        self.local_file: Path = Path(config.LOCAL_DATA_FILE)
        self._lock = threading.Lock()

        # boto3 resources are created lazily when USE_AWS is enabled.
        self._dynamodb = None
        self._users_table = None
        self._bookings_table = None
        self._history_table = None

        if self.use_aws:
            self._init_aws_tables()
        else:
            self._ensure_local_store()

    def _init_aws_tables(self) -> None:
        """Initialize boto3 DynamoDB resource using the default credential chain.

        On EC2, boto3 automatically retrieves temporary credentials from the
        attached IAM Role metadata service (IMDSv2).
        """
        if boto3 is None:
            raise DataStoreError(
                "boto3 is not installed. Run `pip install -r requirements.txt` to enable AWS DynamoDB."
            )
        try:
            self._dynamodb = boto3.resource("dynamodb", region_name=self.aws_region)
            self._users_table = self._dynamodb.Table(self.users_table_name)
            self._bookings_table = self._dynamodb.Table(self.bookings_table_name)
            self._history_table = self._dynamodb.Table(self.history_table_name)
            logger.info(
                "DynamoDBService configured for AWS region %s (tables: %s, %s, %s)",
                self.aws_region,
                self.users_table_name,
                self.bookings_table_name,
                self.history_table_name,
            )
        except (BotoCoreError, ClientError) as exc:
            logger.exception("Failed to initialize boto3 DynamoDB resource: %s", exc)
            raise DataStoreError(
                "Could not initialize Amazon DynamoDB. Verify AWS_REGION and IAM role."
            ) from exc

    # ------------------------------------------------------------------
    # Local JSON fallback helpers (used when USE_AWS=false)
    # ------------------------------------------------------------------
    def _ensure_local_store(self) -> None:
        self.local_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.local_file.exists():
            initial = {"users": {}, "bookings": {}, "history": {}}
            self.local_file.write_text(json.dumps(initial, indent=2), encoding="utf-8")

    def _read_local(self) -> dict[str, Any]:
        self._ensure_local_store()
        try:
            return json.loads(self.local_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.exception("Failed to read local store: %s", exc)
            raise DataStoreError("Local data store could not be read.") from exc

    def _write_local(self, payload: dict[str, Any]) -> None:
        self.local_file.parent.mkdir(parents=True, exist_ok=True)
        temp_file = self.local_file.with_suffix(".tmp")
        temp_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp_file.replace(self.local_file)

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------
    def get_storage_status(self) -> dict[str, str]:
        """Return human-readable info about the active storage backend."""
        if self.use_aws:
            return {
                "mode": "AWS DynamoDB",
                "badge": "aws",
                "region": self.aws_region,
                "users_table": self.users_table_name,
                "bookings_table": self.bookings_table_name,
                "history_table": self.history_table_name,
            }
        return {
            "mode": "Local Demo Store",
            "badge": "local",
            "region": "Local JSON (AWS not connected)",
            "users_table": str(self.local_file.name),
            "bookings_table": str(self.local_file.name),
            "history_table": str(self.local_file.name),
        }

    # ------------------------------------------------------------------
    # User operations (Table: TravelGo_Users | PK: email)
    # ------------------------------------------------------------------
    def create_user(self, user_data: dict[str, Any]) -> dict[str, Any]:
        """Register a new user account. Fails if the email already exists."""
        email = user_data["email"].strip().lower()
        item = {
            **user_data,
            "email": email,
            "created_at": user_data.get("created_at") or utc_now_iso(),
            "updated_at": utc_now_iso(),
        }

        if self.use_aws:
            try:
                self._users_table.put_item(
                    Item=_to_dynamodb(item),
                    ConditionExpression="attribute_not_exists(email)",
                )
                return item
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    raise ValueError("An account with this email already exists.") from exc
                logger.exception("DynamoDB create_user failed: %s", exc)
                raise DataStoreError("Unable to create user account in DynamoDB.") from exc
            except BotoCoreError as exc:
                logger.exception("BotoCore error in create_user: %s", exc)
                raise DataStoreError("Unable to reach Amazon DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            if email in store["users"]:
                raise ValueError("An account with this email already exists.")
            store["users"][email] = item
            self._write_local(store)
        return item

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        """Fetch a user profile by email address."""
        normalized = email.strip().lower()
        if not normalized:
            return None

        if self.use_aws:
            try:
                response = self._users_table.get_item(Key={"email": normalized})
                item = response.get("Item")
                return _from_dynamodb(item) if item else None
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB get_user_by_email failed: %s", exc)
                raise DataStoreError("Unable to retrieve user details from DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            user = store["users"].get(normalized)
            return dict(user) if user else None

    def update_user_profile(
        self, email: str, full_name: str, phone: str, city: str
    ) -> dict[str, Any]:
        """Update editable profile fields for an existing user."""
        normalized = email.strip().lower()
        updated_at = utc_now_iso()

        if self.use_aws:
            try:
                response = self._users_table.update_item(
                    Key={"email": normalized},
                    UpdateExpression=(
                        "SET full_name = :n, phone = :p, city = :c, updated_at = :u"
                    ),
                    ExpressionAttributeValues={
                        ":n": full_name.strip(),
                        ":p": phone.strip(),
                        ":c": city.strip(),
                        ":u": updated_at,
                    },
                    ReturnValues="ALL_NEW",
                )
                return _from_dynamodb(response["Attributes"])
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB update_user_profile failed: %s", exc)
                raise DataStoreError("Unable to update profile in DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            if normalized not in store["users"]:
                raise ValueError("User account not found.")
            store["users"][normalized]["full_name"] = full_name.strip()
            store["users"][normalized]["phone"] = phone.strip()
            store["users"][normalized]["city"] = city.strip()
            store["users"][normalized]["updated_at"] = updated_at
            self._write_local(store)
            return dict(store["users"][normalized])

    # ------------------------------------------------------------------
    # Booking operations (Table: TravelGo_Bookings | PK: user_email, SK: booking_id)
    # History operations (Table: TravelGo_BookingHistory | PK: user_email, SK: event_key)
    # ------------------------------------------------------------------
    def _build_history_event(
        self, booking: dict[str, Any], action: str, note: str = ""
    ) -> dict[str, Any]:
        timestamp = utc_now_iso()
        return {
            "user_email": booking["user_email"],
            "event_key": f"{timestamp}#{booking['booking_id']}#{action}",
            "booking_id": booking["booking_id"],
            "booking_type": booking["booking_type"],
            "title": booking.get("title", ""),
            "action": action,
            "status": booking["status"],
            "amount": booking.get("total_price", 0),
            "note": note,
            "timestamp": timestamp,
        }

    def create_booking(self, booking_data: dict[str, Any]) -> dict[str, Any]:
        """Persist a new booking and record a CREATED event in booking history."""
        user_email = booking_data["user_email"].strip().lower()
        booking = {
            **booking_data,
            "user_email": user_email,
            "status": booking_data.get("status", "Confirmed"),
            "created_at": booking_data.get("created_at") or utc_now_iso(),
            "updated_at": utc_now_iso(),
        }
        history_event = self._build_history_event(
            booking,
            action="BOOKED",
            note=f"{booking['booking_type']} booking confirmed for {booking.get('travel_date', '')}.",
        )

        if self.use_aws:
            try:
                self._bookings_table.put_item(Item=_to_dynamodb(booking))
                self._history_table.put_item(Item=_to_dynamodb(history_event))
                return booking
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB create_booking failed: %s", exc)
                raise DataStoreError("Unable to save booking in DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            store["bookings"].setdefault(user_email, {})[booking["booking_id"]] = booking
            store["history"].setdefault(user_email, []).append(history_event)
            self._write_local(store)
        return booking

    def get_user_bookings(self, user_email: str) -> list[dict[str, Any]]:
        """Return all bookings for a user, ordered newest first."""
        normalized = user_email.strip().lower()

        if self.use_aws:
            try:
                response = self._bookings_table.query(
                    KeyConditionExpression=Key("user_email").eq(normalized)
                )
                items = [_from_dynamodb(i) for i in response.get("Items", [])]
                return sorted(items, key=lambda b: b.get("created_at", ""), reverse=True)
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB get_user_bookings failed: %s", exc)
                raise DataStoreError("Unable to load bookings from DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            items = list(store["bookings"].get(normalized, {}).values())
            return sorted(items, key=lambda b: b.get("created_at", ""), reverse=True)

    def get_booking(self, user_email: str, booking_id: str) -> dict[str, Any] | None:
        """Fetch a single booking owned by the specified user."""
        normalized = user_email.strip().lower()

        if self.use_aws:
            try:
                response = self._bookings_table.get_item(
                    Key={"user_email": normalized, "booking_id": booking_id}
                )
                item = response.get("Item")
                return _from_dynamodb(item) if item else None
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB get_booking failed: %s", exc)
                raise DataStoreError("Unable to load booking details from DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            item = store["bookings"].get(normalized, {}).get(booking_id)
            return dict(item) if item else None

    def cancel_booking(
        self, user_email: str, booking_id: str, reason: str = ""
    ) -> dict[str, Any]:
        """Cancel a confirmed booking and record a CANCELLED event in history."""
        normalized = user_email.strip().lower()
        existing = self.get_booking(normalized, booking_id)
        if not existing:
            raise ValueError("Booking not found.")
        if existing.get("status") == "Cancelled":
            raise ValueError("This booking is already cancelled.")

        cancelled_at = utc_now_iso()
        clean_reason = reason.strip() or "Cancelled by user"

        if self.use_aws:
            try:
                response = self._bookings_table.update_item(
                    Key={"user_email": normalized, "booking_id": booking_id},
                    UpdateExpression=(
                        "SET #st = :st, cancelled_at = :ca, "
                        "cancellation_reason = :r, updated_at = :u"
                    ),
                    ExpressionAttributeNames={"#st": "status"},
                    ExpressionAttributeValues={
                        ":st": "Cancelled",
                        ":ca": cancelled_at,
                        ":r": clean_reason,
                        ":u": cancelled_at,
                    },
                    ReturnValues="ALL_NEW",
                )
                updated = _from_dynamodb(response["Attributes"])
                history_event = self._build_history_event(
                    updated, action="CANCELLED", note=clean_reason
                )
                self._history_table.put_item(Item=_to_dynamodb(history_event))
                return updated
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB cancel_booking failed: %s", exc)
                raise DataStoreError("Unable to cancel booking in DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            booking = store["bookings"].get(normalized, {}).get(booking_id)
            if not booking:
                raise ValueError("Booking not found.")
            booking["status"] = "Cancelled"
            booking["cancelled_at"] = cancelled_at
            booking["cancellation_reason"] = clean_reason
            booking["updated_at"] = cancelled_at
            history_event = self._build_history_event(
                booking, action="CANCELLED", note=clean_reason
            )
            store["history"].setdefault(normalized, []).append(history_event)
            self._write_local(store)
            return dict(booking)

    def get_booking_history(self, user_email: str) -> list[dict[str, Any]]:
        """Return booking audit history events for a user, newest first."""
        normalized = user_email.strip().lower()

        if self.use_aws:
            try:
                response = self._history_table.query(
                    KeyConditionExpression=Key("user_email").eq(normalized),
                    ScanIndexForward=False,
                )
                return [_from_dynamodb(i) for i in response.get("Items", [])]
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB get_booking_history failed: %s", exc)
                raise DataStoreError("Unable to load booking history from DynamoDB.") from exc

        with self._lock:
            store = self._read_local()
            events = list(store["history"].get(normalized, []))
            return sorted(events, key=lambda e: e.get("timestamp", ""), reverse=True)

    # ------------------------------------------------------------------
    # Bus seat availability helper
    # ------------------------------------------------------------------
    def get_booked_seats(self, service_id: str, travel_date: str) -> set[str]:
        """Return seats already confirmed for a specific bus and travel date.

        NOTE FOR PRODUCTION SCALE:
        On DynamoDB this uses a filtered scan for beginner simplicity (only 3
        tables required). For high-traffic production systems, add a Global
        Secondary Index (GSI) keyed by `service_date_key` (`BUS#<id>#<date>`).
        """
        taken: set[str] = set()

        if self.use_aws:
            try:
                filter_expr = (
                    Attr("booking_type").eq("Bus")
                    & Attr("service_id").eq(service_id)
                    & Attr("travel_date").eq(travel_date)
                    & Attr("status").eq("Confirmed")
                )
                scan_kwargs: dict[str, Any] = {
                    "FilterExpression": filter_expr,
                    "ProjectionExpression": "seats",
                }
                while True:
                    response = self._bookings_table.scan(**scan_kwargs)
                    for item in response.get("Items", []):
                        for seat in item.get("seats", []):
                            taken.add(str(seat))
                    last_key = response.get("LastEvaluatedKey")
                    if not last_key:
                        break
                    scan_kwargs["ExclusiveStartKey"] = last_key
                return taken
            except (ClientError, BotoCoreError) as exc:
                logger.exception("DynamoDB get_booked_seats failed: %s", exc)
                raise DataStoreError("Unable to check bus seat availability.") from exc

        with self._lock:
            store = self._read_local()
            for user_bookings in store["bookings"].values():
                for booking in user_bookings.values():
                    if (
                        booking.get("booking_type") == "Bus"
                        and booking.get("service_id") == service_id
                        and booking.get("travel_date") == travel_date
                        and booking.get("status") == "Confirmed"
                    ):
                        for seat in booking.get("seats", []):
                            taken.add(str(seat))
        return taken
