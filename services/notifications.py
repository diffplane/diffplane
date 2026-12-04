"""Process-wide notification manager.

Held here rather than as a module global in main so that the deployment service can
reach it without importing the application. Mirrors the accessor pattern in
`core.policy`.
"""

import logging
from typing import Optional

from notifications import NotificationManager, get_notification_manager

logger = logging.getLogger(__name__)

_manager: Optional[NotificationManager] = None


def init_notification_manager() -> Optional[NotificationManager]:
    """Build the manager from current configuration. Called at startup and whenever
    notification settings are saved."""
    global _manager
    _manager = get_notification_manager()
    if _manager and _manager.clients:
        logger.info(f"✅ Initialized {len(_manager.clients)} notification client(s)")
    else:
        logger.info("ℹ️  No notification clients configured")
    return _manager


def get_manager() -> Optional[NotificationManager]:
    return _manager
