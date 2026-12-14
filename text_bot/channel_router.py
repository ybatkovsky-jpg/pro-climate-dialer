"""
Channel Router — determines which messaging channel to use.

Routing logic:
  1. Check DEF code → determine operator
  2. МТС → MAX messenger (via ЧтоCRM)
  3. Other operators → Telegram (via ЧтоCRM)
  4. Override available via explicit channel parameter
"""

import logging
import re
from typing import Optional

from middleware.database import def_code_repo

logger = logging.getLogger(__name__)


class ChannelRouter:
    """
    Routes messages to the appropriate channel based on phone number.

    Uses DEF-code lookup to determine the mobile operator,
    then maps to the appropriate messaging channel.
    """

    def route(self, phone: str, preferred_channel: Optional[str] = None) -> str:
        """
        Determine the best channel for a phone number.

        Args:
            phone: Phone number in any format
            preferred_channel: Override channel ("max" or "telegram")

        Returns:
            Channel name: "max" or "telegram"
        """
        # A DEF prefix is only a routing hint (number portability exists),
        # not proof of an operator or a messaging account.
        if not isinstance(phone, str) or not re.fullmatch(r"\+?[0-9 ()-]{10,25}", phone):
            raise ValueError("valid Russian mobile number required")
        digits = re.sub(r"[ ()-]", "", phone).lstrip("+")
        if len(digits) == 10 and digits.startswith("9"):
            digits = "7" + digits
        elif len(digits) == 11 and digits.startswith("8"):
            digits = "7" + digits[1:]
        if not re.fullmatch(r"79[0-9]{9}", digits):
            raise ValueError("valid Russian mobile number required")
        if preferred_channel is not None:
            if preferred_channel not in ("max", "telegram"):
                raise ValueError("unsupported preferred channel")
            return preferred_channel
        channel = def_code_repo.get_route(digits)
        if channel not in ("max", "telegram"):
            raise RuntimeError("unsupported stored route")
        return channel

    def route_batch(self, phones: list[str]) -> dict[str, list[str]]:
        """
        Route a batch of phone numbers to channels.

        Returns:
            {"max": ["phone1", ...], "telegram": ["phone2", ...]}
        """
        result = {"max": [], "telegram": []}
        for phone in phones:
            channel = self.route(phone)
            result.setdefault(channel, []).append(phone)
        return result


# Singleton
channel_router = ChannelRouter()
