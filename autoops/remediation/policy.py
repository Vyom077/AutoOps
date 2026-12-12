"""Policy gate: may an action run without a human?"""

from __future__ import annotations

from dataclasses import dataclass

from autoops.config import Mode
from autoops.profiles import Approval, ProjectProfile
from autoops.remediation.catalog import get_spec
from autoops.settings_store import RuntimeSettings


@dataclass(frozen=True)
class PolicyDecision:
    auto: bool
    reason: str


def effective_mode(profile: ProjectProfile | None, settings: RuntimeSettings) -> Mode:
    if profile is not None and profile.mode_override is not None:
        return profile.mode_override
    return settings.mode


def effective_approval(profile: ProjectProfile, action: str, target: str) -> Approval:
    """Approval from the profile rule; high-risk catalog actions always need a human."""
    rule = profile.rule_for(action, target)
    if rule is None:
        raise ValueError(f"{action} on {target} is not allowlisted for {profile.project}")
    if get_spec(action).risk == "high":
        return Approval.HUMAN
    return rule.approval


def decide(
    *,
    profile: ProjectProfile,
    action: str,
    target: str,
    settings: RuntimeSettings,
    auto_actions_last_hour: int,
) -> PolicyDecision:
    mode = effective_mode(profile, settings)
    approval = effective_approval(profile, action, target)
    if approval == Approval.HUMAN:
        return PolicyDecision(False, f"`{action}` on `{target}` requires human approval")
    if mode != Mode.AUTONOMOUS:
        return PolicyDecision(False, "approval mode: every action needs a click")
    if not settings.auto_remediation_enabled:
        return PolicyDecision(False, "auto-remediation kill-switch is off")
    if auto_actions_last_hour >= settings.max_auto_actions_per_hour:
        return PolicyDecision(
            False,
            f"rate limit reached ({auto_actions_last_hour}/"
            f"{settings.max_auto_actions_per_hour} automatic actions in the last hour)",
        )
    return PolicyDecision(True, "autonomous mode, low-risk allowlisted action: running it")
