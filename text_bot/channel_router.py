"""
Channel Router — determines which messaging channel to use.

Routing logic:
  1. Check DEF code → determine operator
  2. МТС → MAX messenger (via ЧтоCRM)
  3. Other operators → Telegram (via ЧтоCRM)
  4. Override available via explicit channel parameter
"""

import logging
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
        if preferred_channel:
            return preferred_channel

        return def_code_repo.get_route(phone)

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
