from dataclasses import dataclass
from datetime import date

from app.planning.schema import ProposedTask, RequiredSkill, competency_name, ordered_tasks

EPSILON = 1e-8


@dataclass(frozen=True)
class Member:
    user_id: int
    weekly_hours: int | None
    skills: dict[str, tuple[int, bool]]
    previous_hours: float = 0


@dataclass(frozen=True)
class Factors:
    skills: float
    availability: float
    balance: float
    interest: float

    @property
    def score(self) -> float:
        return .40 * self.skills + .25 * self.availability + .25 * self.balance + .10 * self.interest


@dataclass(frozen=True)
class Decision:
    user_id: int | None
    factors: Factors | None = None
    reason: str = ""
    support_id: int | None = None
    invalid: bool = False


def capacity(weekly_hours: int | None, starts: date, ends: date) -> float:
    return (weekly_hours or 0) * max(0, (ends - starts).days + 1) / 7


def skill_fit(member: Member, required: RequiredSkill) -> tuple[float, bool, bool]:
    declared = member.skills.get(competency_name(required.name).casefold())
    if declared is None:
        return 0, False, False
    level, interest = declared
    return min(1, level / required.level) if required.level else 1, interest, level >= required.level


def allocate(
    tasks: list[ProposedTask], members: list[Member], starts: date, ends: date,
    fixed: dict[str, int | None],
) -> tuple[dict[str, Decision], dict[int, float]]:
    """Calendario voraz: reparte la capacidad semanal uniformemente entre siete días."""
    load = {member.user_id: member.previous_hours for member in members}
    by_id = {member.user_id: member for member in members}
    free = {
        member.user_id: member.previous_hours / (member.weekly_hours / 7) if member.weekly_hours else 0
        for member in members
    }
    finish: dict[str, float] = {}
    results: dict[str, Decision] = {}
    for task in ordered_tasks(tasks):
        pinned = fixed.get(task.key)
        if any(key not in finish for key in task.dependencies):
            results[task.key] = Decision(None, reason="Falta un prerrequisito con responsable viable.", invalid=pinned is not None)
            continue
        earliest = max((finish[key] for key in task.dependencies), default=0.0)
        days = (task.deadline - starts).days + 1
        candidates: dict[int, tuple[Factors, float]] = {}
        rejected: dict[int, str] = {}
        for member in members:
            member_id = member.user_id
            fits = [skill_fit(member, skill) for skill in task.skills]
            if any(skill.essential and not fit[2] for skill, fit in zip(task.skills, fits, strict=True)):
                rejected[member_id] = "Falta declarar o alcanzar un nivel indispensable."
                continue
            rate = (member.weekly_hours or 0) / 7
            begin = max(earliest, free[member_id])
            if rate <= 0 or (days - begin) * rate + EPSILON < task.hours:
                rejected[member_id] = "La disponibilidad restante no cubre el esfuerzo antes de la fecha límite."
                continue
            # Factores 0–100: ajuste medio; capacidad restante hasta el vencimiento;
            # capacidad libre en todo el horizonte; proporción de intereses declarados.
            factors = Factors(
                100 * sum(fit[0] for fit in fits) / len(fits) if fits else 100,
                100 * (days - begin) / days,
                100 * max(0, 1 - load[member_id] / capacity(member.weekly_hours, starts, ends)),
                100 * sum(fit[1] for fit in fits) / len(fits) if fits else 0,
            )
            candidates[member_id] = (factors, begin + task.hours / rate)
        eligible = sorted(candidates, key=lambda user_id: (-candidates[user_id][0].score, user_id))
        chosen = pinned if task.key in fixed else (eligible[0] if eligible else None)
        if chosen not in candidates:
            reason = rejected.get(chosen, "El responsable seleccionado no pertenece al equipo.") if chosen is not None else (
                "Actividad sin responsable seleccionado." if candidates else
                "Nadie cumple los niveles indispensables y las horas necesarias antes del vencimiento."
            )
            results[task.key] = Decision(None, reason=reason, invalid=chosen is not None)
            continue
        factors, end = candidates[chosen]
        support = next((other for other in eligible if other != chosen and any(
            skill_fit(by_id[other], skill)[0] > skill_fit(by_id[chosen], skill)[0]
            for skill in task.skills
        )), None) if factors.skills < 100 else None
        results[task.key] = Decision(chosen, factors, support_id=support)
        load[chosen] += task.hours
        finish[task.key] = free[chosen] = end
    return results, load
