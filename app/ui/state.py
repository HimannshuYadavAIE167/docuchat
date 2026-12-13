from dataclasses import dataclass, field


@dataclass
class WorkspaceUIState:
    selected_scope_ids: list[str] = field(default_factory=list)
    active_right_tab: str = "Documents"
    stop_signal: dict = field(default_factory=lambda: {"stop": False})
    is_streaming: bool = False