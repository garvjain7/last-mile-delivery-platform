"""Explicit environment-only configuration for black-box E2E runs."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Credentials:
    identifier: str
    identifier_field: str
    password: str


@dataclass(frozen=True)
class Settings:
    core_api_url: str
    public_origin: str
    driver_gateway_url: str | None
    control_tower_url: str | None
    request_timeout_s: float
    convergence_timeout_s: float
    poll_initial_s: float
    poll_max_s: float
    environment: str
    allow_mutations: bool
    actors: dict[str, Credentials]
    delivery_addresses: list[str]
    recipient_phone: str | None
    parcel_weight_kg: float | None
    parcel_volume_m3: float | None
    confirm_delivery_email: bool
    shift_duration_hours: float

    @classmethod
    def from_environment(cls) -> "Settings":
        # Do not load dotenv files: test credentials and targets must be explicitly
        # supplied by the shell, CI secret store, or a secure runner.
        core_api_url = os.getenv("E2E_CORE_API_URL", "").strip().rstrip("/")
        if not core_api_url:
            raise ValueError("Set E2E_CORE_API_URL to the test Core API base URL.")
        if not core_api_url.startswith(("http://", "https://")):
            raise ValueError("E2E_CORE_API_URL must use http:// or https://.")
        parsed_core_url = urlsplit(core_api_url)
        if not parsed_core_url.hostname or parsed_core_url.username or parsed_core_url.password or parsed_core_url.query or parsed_core_url.fragment:
            raise ValueError("E2E_CORE_API_URL must not contain credentials, query parameters, or fragments.")

        actors: dict[str, Credentials] = {}
        for role in ("customer", "merchant", "dispatcher", "fleet_manager", "driver", "admin"):
            prefix = f"E2E_{role.upper()}"
            email = os.getenv(f"{prefix}_EMAIL", "").strip()
            phone = os.getenv(f"{prefix}_PHONE", "").strip()
            password = os.getenv(f"{prefix}_PASSWORD", "")
            if email or phone or password:
                if bool(email) == bool(phone) or not password:
                    raise ValueError(f"Provide exactly one of {prefix}_EMAIL or {prefix}_PHONE, plus {prefix}_PASSWORD.")
                actors[role] = Credentials(
                    identifier=email or phone,
                    identifier_field="email" if email else "phone",
                    password=password,
                )

        addresses_raw = os.getenv("E2E_DELIVERY_ADDRESSES_JSON", "[]")
        try:
            addresses = json.loads(addresses_raw)
        except json.JSONDecodeError as exc:
            raise ValueError("E2E_DELIVERY_ADDRESSES_JSON must be a JSON array of addresses.") from exc
        if not isinstance(addresses, list) or any(not isinstance(item, str) or not item.strip() for item in addresses):
            raise ValueError("E2E_DELIVERY_ADDRESSES_JSON must contain non-empty strings only.")

        request_timeout_s = float(os.getenv("E2E_REQUEST_TIMEOUT_SECONDS", "15"))
        convergence_timeout_s = float(os.getenv("E2E_CONVERGENCE_TIMEOUT_SECONDS", "120"))
        poll_initial_s = float(os.getenv("E2E_POLL_INITIAL_SECONDS", "0.25"))
        poll_max_s = float(os.getenv("E2E_POLL_MAX_SECONDS", "2"))
        shift_duration_hours = float(os.getenv("E2E_SHIFT_DURATION_HOURS", "8"))
        if min(request_timeout_s, convergence_timeout_s, poll_initial_s, poll_max_s, shift_duration_hours) <= 0:
            raise ValueError("Timeout, polling, and shift values must be positive.")
        if poll_max_s < poll_initial_s:
            raise ValueError("E2E_POLL_MAX_SECONDS must be at least E2E_POLL_INITIAL_SECONDS.")

        def validate_base_url(name: str, value: str) -> str | None:
            value = value.strip().rstrip("/")
            if not value:
                return None
            parsed = urlsplit(value)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise ValueError(f"{name} must be an HTTP(S) URL without credentials, query parameters, or fragments.")
            return value

        public_origin = validate_base_url("E2E_PUBLIC_ORIGIN", os.getenv("E2E_PUBLIC_ORIGIN", core_api_url)) or core_api_url
        gateway_url = validate_base_url("E2E_DRIVER_GATEWAY_URL", os.getenv("E2E_DRIVER_GATEWAY_URL", ""))
        control_tower_url = validate_base_url("E2E_CONTROL_TOWER_URL", os.getenv("E2E_CONTROL_TOWER_URL", ""))
        try:
            parcel_weight_kg = float(os.environ["E2E_PARCEL_WEIGHT_KG"]) if os.getenv("E2E_PARCEL_WEIGHT_KG") else None
            parcel_volume_m3 = float(os.environ["E2E_PARCEL_VOLUME_M3"]) if os.getenv("E2E_PARCEL_VOLUME_M3") else None
        except ValueError as exc:
            raise ValueError("E2E parcel dimensions must be numeric.") from exc
        return cls(
            core_api_url=core_api_url,
            public_origin=public_origin,
            driver_gateway_url=gateway_url,
            control_tower_url=control_tower_url,
            request_timeout_s=request_timeout_s,
            convergence_timeout_s=convergence_timeout_s,
            poll_initial_s=poll_initial_s,
            poll_max_s=poll_max_s,
            environment=os.getenv("E2E_ENVIRONMENT", "").strip().lower(),
            allow_mutations=os.getenv("E2E_ALLOW_MUTATIONS", "").strip().lower() == "true",
            actors=actors,
            delivery_addresses=addresses,
            recipient_phone=os.getenv("E2E_RECIPIENT_PHONE", "").strip() or None,
            parcel_weight_kg=parcel_weight_kg,
            parcel_volume_m3=parcel_volume_m3,
            confirm_delivery_email=os.getenv("E2E_CONFIRM_DELIVERY_EMAIL", "").lower() == "true",
            shift_duration_hours=shift_duration_hours,
        )

    def validate_full_run(self) -> None:
        if self.environment != "testing":
            raise ValueError("Full scenarios require E2E_ENVIRONMENT=testing; no business data has been changed.")
        if not self.allow_mutations:
            raise ValueError("Full scenarios require E2E_ALLOW_MUTATIONS=true; no business data has been changed.")
        required_roles = ("customer", "merchant", "dispatcher", "fleet_manager", "driver")
        missing = [role for role in required_roles if role not in self.actors]
        if missing:
            raise ValueError("Missing test credentials for: " + ", ".join(missing))
        if len(self.delivery_addresses) < 2:
            raise ValueError("Full delivery coverage requires at least two test delivery addresses.")
        if not self.recipient_phone or not re.fullmatch(r"\+[1-9][0-9]{7,14}", self.recipient_phone):
            raise ValueError("Set E2E_RECIPIENT_PHONE to a non-customer test phone number.")
        if self.parcel_weight_kg is None or self.parcel_volume_m3 is None:
            raise ValueError("Set E2E_PARCEL_WEIGHT_KG and E2E_PARCEL_VOLUME_M3 for the test parcel.")
        if self.parcel_weight_kg <= 0 or self.parcel_volume_m3 <= 0:
            raise ValueError("Test parcel weight and volume must be positive.")
