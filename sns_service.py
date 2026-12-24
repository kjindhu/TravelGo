"""Amazon SNS notification service for TravelGo.

Sends booking confirmation and cancellation emails through an Amazon SNS topic.
Authentication uses boto3's default AWS credential provider chain (attach an
EC2 IAM role with `sns:Publish` permission on your topic ARN). No AWS access
keys or secret keys are ever hardcoded.

When `USE_AWS=false`, `SNS_ENABLED=false`, or `SNS_TOPIC_ARN` is empty, emails
are safely simulated in the application log so local testing always succeeds.
"""

from __future__ import annotations

import logging
from typing import Any

# boto3 is imported gracefully so local demo testing works seamlessly.
try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:  # pragma: no cover - only triggered when boto3 isn't installed
    boto3 = None
    BotoCoreError = Exception
    ClientError = Exception

logger = logging.getLogger(__name__)


class SNSService:
    """Reusable Amazon SNS email notification helper."""

    def __init__(self, config) -> None:
        self.enabled: bool = bool(
            config.USE_AWS and config.SNS_ENABLED and config.SNS_TOPIC_ARN
        )
        self.aws_region: str = config.AWS_REGION
        self.topic_arn: str = config.SNS_TOPIC_ARN
        self.currency: str = config.CURRENCY_SYMBOL
        self._client = None

        if self.enabled and boto3 is not None:
            try:
                self._client = boto3.client("sns", region_name=self.aws_region)
                logger.info(
                    "SNSService configured for region %s (topic: %s)",
                    self.aws_region,
                    self.topic_arn,
                )
            except (BotoCoreError, ClientError) as exc:
                logger.exception("Failed to initialize SNS client: %s", exc)
                self.enabled = False
        elif self.enabled and boto3 is None:
            logger.warning("SNS_ENABLED is true but boto3 is not installed; simulating emails.")
            self.enabled = False

    def get_status(self) -> dict[str, str]:
        """Return human-readable SNS status for diagnostics and UI banners."""
        if self.enabled:
            return {
                "mode": "Amazon SNS Live",
                "topic_arn": self.topic_arn,
                "region": self.aws_region,
            }
        return {
            "mode": "Simulated Locally (SNS not connected)",
            "topic_arn": self.topic_arn or "Not configured",
            "region": self.aws_region,
        }

    def send_notification(
        self,
        subject: str,
        message: str,
        recipient_email: str,
        booking_type: str = "General",
        event_type: str = "NOTIFICATION",
    ) -> dict[str, Any]:
        """Publish a message to Amazon SNS (or simulate locally if disabled)."""
        # SNS email subjects must be <= 100 characters
        safe_subject = subject[:99]

        if not self.enabled or self._client is None:
            logger.info(
                "[SIMULATED SNS EMAIL] To: %s | Subject: %s\n%s",
                recipient_email,
                safe_subject,
                message,
            )
            return {
                "sent": False,
                "mode": "simulated",
                "detail": "Notification logged locally (enable USE_AWS & SNS_ENABLED for live emails).",
            }

        attributes = {
            "recipient_email": {
                "DataType": "String",
                "StringValue": recipient_email,
            },
            "booking_type": {
                "DataType": "String",
                "StringValue": booking_type,
            },
            "event_type": {
                "DataType": "String",
                "StringValue": event_type,
            },
        }

        try:
            response = self._client.publish(
                TopicArn=self.topic_arn,
                Subject=safe_subject,
                Message=message,
                MessageAttributes=attributes,
            )
            message_id = response.get("MessageId", "")
            logger.info("SNS notification sent (MessageId=%s) to %s", message_id, recipient_email)
            return {
                "sent": True,
                "mode": "aws_sns",
                "message_id": message_id,
                "detail": "Confirmation email dispatched via Amazon SNS.",
            }
        except (ClientError, BotoCoreError) as exc:
            logger.exception("Failed to publish SNS notification: %s", exc)
            return {
                "sent": False,
                "mode": "error",
                "detail": "Booking saved, but SNS email delivery failed. Check IAM role & Topic ARN.",
            }

    def send_booking_confirmation(
        self, user_email: str, user_name: str, booking: dict[str, Any]
    ) -> dict[str, Any]:
        """Send a formatted booking confirmation notification."""
        booking_id = booking["booking_id"]
        booking_type = booking["booking_type"]
        subject = f"TravelGo Booking Confirmed - {booking_type} ({booking_id})"

        details_lines = [
            f"Hello {user_name},",
            "",
            "Your TravelGo booking has been CONFIRMED!",
            "",
            f"Booking ID    : {booking_id}",
            f"Booking Type  : {booking_type}",
            f"Trip / Hotel  : {booking.get('title', '')}",
            f"Route / City  : {booking.get('route_label', '')}",
            f"Date          : {booking.get('travel_date', '')}",
        ]
        if booking.get("check_out_date"):
            details_lines.append(f"Check-out     : {booking['check_out_date']}")
        if booking.get("seats"):
            details_lines.append(f"Selected Seats: {', '.join(booking['seats'])}")
        if booking.get("travel_class"):
            details_lines.append(f"Class / Tier  : {booking['travel_class']}")
        if booking.get("passenger_name"):
            details_lines.append(f"Primary Guest : {booking['passenger_name']}")

        details_lines.extend(
            [
                f"Total Paid    : {self.currency}{booking.get('total_price', 0):,}",
                f"Status        : {booking.get('status', 'Confirmed')}",
                "",
                "Thank you for choosing TravelGo. Have a safe and pleasant journey!",
                "— The TravelGo Team",
            ]
        )

        return self.send_notification(
            subject=subject,
            message="\n".join(details_lines),
            recipient_email=user_email,
            booking_type=booking_type,
            event_type="BOOKING_CONFIRMED",
        )

    def send_booking_cancellation(
        self, user_email: str, user_name: str, booking: dict[str, Any], reason: str = ""
    ) -> dict[str, Any]:
        """Send a formatted booking cancellation notification."""
        booking_id = booking["booking_id"]
        booking_type = booking["booking_type"]
        subject = f"TravelGo Booking Cancelled - {booking_type} ({booking_id})"

        message = "\n".join(
            [
                f"Hello {user_name},",
                "",
                "Your TravelGo booking has been CANCELLED.",
                "",
                f"Booking ID   : {booking_id}",
                f"Booking Type : {booking_type}",
                f"Trip / Hotel : {booking.get('title', '')}",
                f"Date         : {booking.get('travel_date', '')}",
                f"Reason       : {reason or 'Cancelled by user'}",
                f"Refund Note  : {self.currency}{booking.get('total_price', 0):,} eligible as per policy.",
                f"Status       : Cancelled",
                "",
                "If you did not request this cancellation, please contact TravelGo support.",
                "— The TravelGo Team",
            ]
        )

        return self.send_notification(
            subject=subject,
            message=message,
            recipient_email=user_email,
            booking_type=booking_type,
            event_type="BOOKING_CANCELLED",
        )
