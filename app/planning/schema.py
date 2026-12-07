from datetime import date
from typing import Annotated, Literal
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field

MAX_TASKS = 15
INSTRUCTIONS_LIMIT = 12_000


def competency_name(value: str) -> str:
    return normalize("NFC", " ".join(value.split()))


class StructuredModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


Title = Annotated[str, Field(min_length=1, max_length=150)]
SkillName = Annotated[str, Field(min_length=1, max_length=120)]
Note = Annotated[str, Field(min_length=1, max_length=1500)]
TaskKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,20}$")]


class RequiredSkill(StructuredModel):
    name: SkillName
    level: Annotated[int, Field(ge=0, le=3)]
    essential: bool


class ProposedTask(StructuredModel):
    key: TaskKey
    title: Title
    description: Note
    skills: list[RequiredSkill] = Field(max_length=15)
    difficulty: Literal["baja", "media", "alta"]
    hours: Annotated[float, Field(ge=0.01, le=168, allow_inf_nan=False)]
    priority: Literal["baja", "media", "alta", "crítica"]
    dependencies: list[TaskKey] = Field(max_length=MAX_TASKS - 1)
    deadline: date
    evidence: Note
    criteria: list[Note] = Field(min_length=1, max_length=10)


class Proposal(StructuredModel):
    summary: Annotated[str, Field(max_length=3000)]
    requirements: list[Note] = Field(max_length=20)
    deliverables: list[Note] = Field(max_length=20)
    competencies: list[SkillName] = Field(max_length=30)
    restrictions: list[Note] = Field(max_length=20)
    missing_information: list[Note] = Field(max_length=20)
    tasks: list[ProposedTask] = Field(max_length=MAX_TASKS)


def empty_proposal() -> Proposal:
    return Proposal(
        summary="", requirements=[], deliverables=[], competencies=[], restrictions=[],
        missing_information=[], tasks=[],
    )


def validate_proposal(proposal: Proposal, starts: date, ends: date) -> None:
    skills = [competency_name(name).casefold() for name in proposal.competencies]
    if len(skills) != len(set(skills)):
        raise ValueError("Hay competencias repetidas en la propuesta.")
    tasks = {task.key: task for task in proposal.tasks}
    if len(tasks) != len(proposal.tasks):
        raise ValueError("Los identificadores de actividad deben ser únicos.")
    for task in proposal.tasks:
        if not starts <= task.deadline <= ends:
            raise ValueError(f"La fecha de «{task.title}» debe estar dentro del horizonte del proyecto.")
        if len(task.dependencies) != len(set(task.dependencies)) or any(key not in tasks for key in task.dependencies):
            raise ValueError(f"«{task.title}» tiene dependencias repetidas o inexistentes.")
        used = [competency_name(skill.name).casefold() for skill in task.skills]
        if len(used) != len(set(used)) or set(used) - set(skills):
            raise ValueError(f"Revisa las competencias de «{task.title}»; deben existir y no repetirse.")
    ordered_tasks(proposal.tasks)
    for task in proposal.tasks:
        if any(tasks[key].deadline > task.deadline for key in task.dependencies):
            raise ValueError(f"Una dependencia de «{task.title}» vence después de esa actividad.")


PRIORITY = {"baja": 0, "media": 1, "alta": 2, "crítica": 3}


def ordered_tasks(tasks: list[ProposedTask]) -> list[ProposedTask]:
    pending = {task.key: task for task in tasks}
    ordered = []
    while pending:
        ready = [task for task in pending.values() if not set(task.dependencies) & pending.keys()]
        if not ready:
            raise ValueError("Las dependencias forman un ciclo.")
        task = min(ready, key=lambda item: (item.deadline, -PRIORITY[item.priority], item.key))
        ordered.append(pending.pop(task.key))
    return ordered
