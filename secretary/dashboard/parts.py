"""What every group of dashboard routes shares, built once by `create_dashboard_app`."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from secretary.chat.service import UnifiedChatService
from secretary.config import Settings
from secretary.dashboard.data import Collector
from secretary.dashboard.events import EventBus
from secretary.safety.approval_token import ApprovalBroker


@dataclass
class DashboardParts:
    settings: Settings
    db_path: Path | str
    data_dir: Path
    llm: Any
    sandbox_public: bool
    telemetry_interval: float
    bus: EventBus
    collector: Collector
    approval_broker: ApprovalBroker
    chat_service: UnifiedChatService
    collect_state: dict[str, Any]
    # the cross-site guards (safety/cross_site.py): every mutating route depends on one of them
    guard_mutation: Callable[..., Any]
    guard_action: Callable[..., Any]
    guard_upload: Callable[..., Any]
    guard_file: Callable[..., Any]
    _now: Callable[[], datetime]
    _on_unlocked: Callable[[], None]
    _no_my_data_in_sandbox: Callable[[], None]
    _no_privacy_in_sandbox: Callable[[], None]
    codes_store: Any = None
    codes_watcher: Any = None
    codes_clipboard: Any = None
    codes_notifier: Any = None
    ai_room_manager: Any = None
