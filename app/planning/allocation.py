from dataclasses import dataclass, field, replace
from datetime import date

from app.planning.schema import ProposedTask, RequiredSkill, competency_name, ordered_tasks

EPSILON = 1e-8
RETRY_WIDTH = 48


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
    learning_gaps: tuple[str, ...] = ()


def capacity(weekly_hours: int | None, starts: date, ends: date) -> float:
    return (weekly_hours or 0) * max(0, (ends - starts).days + 1) / 7


def skill_fit(member: Member, required: RequiredSkill) -> tuple[float, bool, bool]:
    declared = member.skills.get(competency_name(required.name).casefold())
    if declared is None:
        return 0, False, False
    level, interest = declared
    return min(1, level / required.level) if required.level else 1, interest, level >= required.level


@dataclass
class Schedule:
    decisions: dict[str, Decision] = field(default_factory=dict)
    load: dict[int, float] = field(default_factory=dict)
    bookings: dict[int, tuple[tuple[float, float], ...]] = field(default_factory=dict)
    finish: dict[str, float] = field(default_factory=dict)
    participants: set[int] = field(default_factory=set)
    assigned: int = 0
    invalid: int = 0
    score: float = 0

    def rank(self) -> tuple:
        # Una elección manual se conserva antes de comparar alternativas automáticas.
        return (-self.invalid, self.assigned, len(self.participants), self.score)


def _candidate(
    task: ProposedTask, member: Member, schedule: Schedule, earliest: float, days: int, total: float,
) -> tuple[Factors, tuple[float, float]] | None:
    rate = (member.weekly_hours or 0) / 7
    if rate <= 0:
        return None
    duration = task.hours / rate
    begin = earliest
    for booked_start, booked_end in schedule.bookings[member.user_id]:
        if begin + duration <= booked_start + EPSILON:
            break
        begin = max(begin, booked_end)
    if begin + duration > days + EPSILON:
        return None
    fits = [skill_fit(member, skill) for skill in task.skills]
    factors = Factors(
        100 * sum(fit[0] for fit in fits) / len(fits) if fits else 100,
        100 * max(0, days - begin - duration) / days,
        100 * max(0, 1 - schedule.load[member.user_id] / total),
        100 * sum(fit[1] for fit in fits) / len(fits) if fits else 0,
    )
    return factors, (begin, begin + duration)


def _explain(
    task: ProposedTask, member: Member, members: list[Member], decision: Decision, waiting: bool,
) -> Decision:
    gaps = []
    for skill in task.skills:
        if skill_fit(member, skill)[2]:
            continue
        declared = member.skills.get(competency_name(skill.name).casefold())
        current = f"nivel declarado {declared[0]}" if declared is not None else "sin declarar"
        attention = "; conviene apoyo" if skill.essential else ""
        gaps.append(f"{skill.name}: {current}; nivel recomendado {skill.level}{attention}")
    support = next((
        other.user_id for other in members if other.user_id != member.user_id and other.weekly_hours
        and any(skill_fit(other, skill)[0] > skill_fit(member, skill)[0] for skill in task.skills)
    ), None)
    reason = "La asignación considera compatibilidad, disponibilidad, carga e interés."
    if gaps:
        reason += " Puede realizar esta actividad, aunque necesitará desarrollar algunos conocimientos."
        if support is None:
            reason += " Conviene reservar tiempo para investigar, practicar o pedir apoyo."
    if waiting:
        reason += " El inicio depende de completar las actividades previas."
    return Decision(member.user_id, decision.factors, reason, support, learning_gaps=tuple(gaps))


def allocate(
    tasks: list[ProposedTask], members: list[Member], starts: date, ends: date,
    fixed: dict[str, int | None], *, dependency_finishes: dict[str, float] | None = None,
    reserved: dict[str, float] | None = None,
) -> tuple[dict[str, Decision], dict[int, float]]:
    """Distribuye con capacidad uniforme y reconsidera elecciones si quedan tareas fuera."""
    ordered = ordered_tasks(tasks)
    reserved = reserved or {}
    completed = dependency_finishes or {}
    by_id = {member.user_id: member for member in sorted(members, key=lambda item: item.user_id)}
    totals = {key: capacity(member.weekly_hours, starts, ends) for key, member in by_id.items()}
    best_rate = max(((member.weekly_hours or 0) / 7 for member in members), default=0.0)
    initial = Schedule(
        load={key: member.previous_hours for key, member in by_id.items()},
        bookings={key: ((0, member.previous_hours * 7 / member.weekly_hours),)
                  if member.weekly_hours and member.previous_hours else () for key, member in by_id.items()},
        finish=dict(completed),
    )

    def search(width: int) -> Schedule:
        schedules = [initial]
        for task in ordered:
            alternatives = []
            pinned = fixed.get(task.key)
            forced = task.key in fixed
            eligible = list(by_id.values())
            if forced:
                eligible = [by_id[pinned]] if pinned in by_id else []
            days = (min(task.deadline, ends) - starts).days + 1
            for current in schedules:
                earliest = max((current.finish.get(key, 0.0) for key in task.dependencies), default=0.0)
                estimate = earliest + (task.hours / best_rate if best_rate else 0)
                if task.key in reserved:
                    if task.key not in completed:
                        current = replace(current, finish={**current.finish, task.key: max(estimate, reserved[task.key])})
                    alternatives.append(current)
                    continue
                for member in eligible:
                    key = member.user_id
                    fit = _candidate(task, member, current, earliest, days, totals[key])
                    if fit is None:
                        continue
                    factors, interval = fit
                    decision = Decision(key, factors)
                    alternatives.append(Schedule(
                        decisions={**current.decisions, task.key: decision},
                        load={**current.load, key: current.load[key] + task.hours},
                        bookings={**current.bookings, key: tuple(sorted((*current.bookings[key], interval)))},
                        finish={**current.finish, task.key: interval[1]},
                        participants=current.participants | {key},
                        assigned=current.assigned + 1, invalid=current.invalid,
                        score=current.score + factors.score,
                    ))
                if forced and pinned is None:
                    viable = any(_candidate(task, member, current, earliest, days, totals[key]) is not None
                                 for key, member in by_id.items())
                    reason = "Sin responsable en este reparto. Revisa las cargas o selecciona otra persona." if viable else ""
                elif pinned is not None and pinned not in by_id:
                    reason = "El responsable seleccionado no pertenece al equipo."
                elif not members:
                    reason = "El equipo no tiene integrantes."
                else:
                    reason = ""
                if not reason:
                    reason = ("No hay suficientes horas disponibles para este esfuerzo antes del vencimiento"
                              + (" considerando el tiempo de las actividades previas." if task.dependencies else ".")
                              + " Revisa las horas estimadas y la fecha límite.")
                # Sin asignación, solo estimamos la duración mínima posible del prerrequisito;
                # no reservamos capacidad ni afirmamos que se podrá iniciar su sucesora.
                alternatives.append(Schedule(
                    decisions={**current.decisions, task.key: Decision(None, reason=reason, invalid=pinned is not None)},
                    load=current.load, bookings=current.bookings, finish={**current.finish, task.key: estimate},
                    participants=current.participants,
                    assigned=current.assigned, invalid=current.invalid + (pinned is not None),
                    score=current.score,
                ))
            schedules = sorted(alternatives, key=Schedule.rank, reverse=True)[:width]
        return schedules[0]

    result = search(1)
    expected = sum(task.key not in reserved and (task.key not in fixed or fixed[task.key] is not None) for task in ordered)
    if result.assigned < expected or len(result.participants) < min(expected, sum(total > 0 for total in totals.values())):
        result = max(result, search(RETRY_WIDTH), key=Schedule.rank)

    for task in ordered:
        decision = result.decisions.get(task.key)
        if decision is not None and decision.user_id is not None:
            result.decisions[task.key] = _explain(
                task, by_id[decision.user_id], list(by_id.values()), decision,
                any(key not in completed for key in task.dependencies),
            )
    return result.decisions, result.load
