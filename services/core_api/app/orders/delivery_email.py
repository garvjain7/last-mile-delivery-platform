"""Delivery confirmation email using the configured platform SMTP connection."""

from __future__ import annotations

import html
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import aiosmtplib

from services.core_api.app.config import config

logger = logging.getLogger(__name__)


async def send_delivery_code(to_address: str, recipient_name: str, code: str, tracking_token: str) -> bool:
    """Email the delivery code after the order commits; never fail order creation on SMTP errors."""
    if not config.smtp_user or not config.smtp_password:
        logger.info("Delivery code email not sent because SMTP is not configured.")
        return False
    safe_name = html.escape(recipient_name, quote=True)
    message = MIMEMultipart("alternative")
    message["Subject"] = f"Your delivery confirmation code · {tracking_token}"
    message["From"] = config.smtp_user
    message["To"] = to_address
    message.attach(MIMEText(
        f"Hello {recipient_name},\n\nYour delivery confirmation code is {code}. "
        f"Share it with your driver when your order {tracking_token} arrives. "
        "This code remains the same until delivery is complete.",
        "plain",
    ))
    message.attach(MIMEText(
        f"<p>Hello {safe_name},</p><p>Your delivery confirmation code is "
        f"<strong style='font-size:24px;letter-spacing:4px'>{code}</strong>.</p>"
        f"<p>Share it with your driver when order <strong>{html.escape(tracking_token)}</strong> arrives. "
        "This code remains the same until delivery is complete.</p>",
        "html",
    ))
    try:
        await aiosmtplib.send(
            message, hostname=config.smtp_host, port=config.smtp_port,
            username=config.smtp_user, password=config.smtp_password,
            start_tls=True, timeout=10,
        )
        return True
    except Exception:
        logger.exception("SMTP failure while sending an order delivery code.")
        return False
