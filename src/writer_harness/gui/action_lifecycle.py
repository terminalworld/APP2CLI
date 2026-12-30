from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable


class UnsafeInflightActionError(RuntimeError):
    pass


@dataclass
class ManagedAction:
    operation: str
    returned: threading.Event = field(default_factory=threading.Event)
    value: Any = None
    error: BaseException | None = None
    thread: threading.Thread | None = None
    error_accepted: bool = False
    settlement_basis: str = "request_returned"

    @property
    def settled(self) -> bool:
        return self.returned.is_set()


def start_managed_action(
    action: Callable[[], Any],
    *,
    operation: str,
    on_return: Callable[[ManagedAction], None] | None = None,
) -> ManagedAction:
    managed = ManagedAction(operation=operation)

    def target() -> None:
        try:
            managed.value = action()
        except BaseException as error:
            managed.error = error
        finally:
            managed.returned.set()
            if on_return is not None:
                on_return(managed)

    managed.thread = threading.Thread(
        target=target,
        name=f"gui-cli-{operation}",
        daemon=False,
    )
    managed.thread.start()
    return managed


def require_settled(
    action: ManagedAction,
    *,
    timeout_seconds: float,
    poll_seconds: float,
) -> Any:
    if timeout_seconds < 0:
        raise ValueError("action settlement timeout cannot be negative")
    if poll_seconds <= 0:
        raise ValueError("action settlement poll interval must be positive")
    if not action.returned.wait(timeout_seconds):
        raise UnsafeInflightActionError(
            "unsafe_inflight_action_timeout: " + action.operation
        )
    if action.thread is not None:
        action.thread.join(timeout=0)
    if action.error is not None and not action.error_accepted:
        raise RuntimeError(
            f"{type(action.error).__name__}: {action.error}"
        ) from action.error
    return action.value


def accept_settled_error(
    action: ManagedAction,
    *,
    settlement_basis: str,
    error_predicate: Callable[[BaseException], bool],
) -> None:
    if not action.settled:
        raise UnsafeInflightActionError(
            "cannot accept an error from an unsettled action: "
            + action.operation
        )
    if not settlement_basis:
        raise ValueError("settlement basis must be non-empty")
    if action.error is not None:
        if not error_predicate(action.error):
            raise RuntimeError(
                f"{type(action.error).__name__}: {action.error}"
            ) from action.error
        action.error_accepted = True
    action.settlement_basis = settlement_basis


def wait_for_post_state_and_settlement(
    predicate: Callable[[], bool],
    action: ManagedAction,
    *,
    timeout_seconds: float,
    return_grace_seconds: float,
    poll_seconds: float,
    settle_after_post_state: (
        Callable[[ManagedAction], None] | None
    ) = None,
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        observed = bool(predicate())
        if observed:
            try:
                require_settled(
                    action,
                    timeout_seconds=return_grace_seconds,
                    poll_seconds=poll_seconds,
                )
            except UnsafeInflightActionError:
                if settle_after_post_state is None:
                    raise
                settle_after_post_state(action)
                require_settled(
                    action,
                    timeout_seconds=return_grace_seconds,
                    poll_seconds=poll_seconds,
                )
            return True
        if action.settled and action.error is not None:
            require_settled(
                action,
                timeout_seconds=0,
                poll_seconds=poll_seconds,
            )
        time.sleep(poll_seconds)
    if not action.settled:
        raise UnsafeInflightActionError(
            "unsafe_inflight_action_timeout: " + action.operation
        )
    require_settled(
        action,
        timeout_seconds=0,
        poll_seconds=poll_seconds,
    )
    return False
