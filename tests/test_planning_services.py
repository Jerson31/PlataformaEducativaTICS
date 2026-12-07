from datetime import date, timedelta
import ssl

import httpx
import pymupdf
import pytest
from openai import APIConnectionError, APITimeoutError, AuthenticationError, RateLimitError
from pydantic import ValidationError

from app.config import Settings
from app.planning import ai
from app.planning.allocation import Member, allocate, capacity
from app.planning.pdf_input import extract_text
from app.planning.schema import Proposal, ProposedTask, RequiredSkill, empty_proposal, validate_proposal

START = date(2027, 1, 1)
END = START + timedelta(days=6)


def make_pdf(content: str | None, pages: int = 1) -> bytes:
    with pymupdf.open() as doc:
        for _ in range(pages):
            page = doc.new_page()
            if content:
                page.insert_text((50, 50), content)
        return doc.tobytes()


def task(key: str = "T1", *, hours: float = 2, deadline: date = END, dependencies=(), skills=()) -> ProposedTask:
    return ProposedTask(
        key=key, title=f"Actividad {key}", description="Preparar un documento.",
        skills=list(skills), difficulty="media", hours=hours, priority="alta",
        dependencies=list(dependencies), deadline=deadline, evidence="Documento",
        criteria=["Incluye una revisión."],
    )


def test_pdf_extracts_text_and_rejects_invalid_or_empty_documents():
    options = {"max_bytes": 1024 * 1024, "max_pages": 1}
    assert extract_text("curso.PDF", make_pdf("Entregar un informe."), **options) == "Entregar un informe."
    for name, content, pattern in [
        ("x.txt", b"no", "PDF válido"),
        ("x.pdf", b"%PDF-incorrecto", "leer el PDF|dañado"),
        ("x.pdf", make_pdf(None), "no contiene texto"),
        ("x.pdf", make_pdf("Texto", pages=2), "1 páginas"),
    ]:
        with pytest.raises(ValueError, match=pattern):
            extract_text(name, content, **options)
    with pytest.raises(ValueError, match="tamaño"):
        extract_text("x.pdf", make_pdf("Texto"), max_bytes=10, max_pages=10)


def test_structured_validation_checks_schema_dates_levels_and_graph():
    draft = empty_proposal()
    draft.tasks = [task("A"), task("B", dependencies=["A"])]
    validate_proposal(draft, START, END)
    with pytest.raises(ValidationError):
        Proposal.model_validate({"summary": "Incompleta"})
    with pytest.raises(ValidationError):
        RequiredSkill(name="Diseño", level=4, essential=True)
    draft.tasks[0].dependencies = ["B"]
    with pytest.raises(ValueError, match="ciclo"):
        validate_proposal(draft, START, END)
    draft.tasks[0].dependencies = ["fuera"]
    with pytest.raises(ValueError, match="inexistentes"):
        validate_proposal(draft, START, END)
    draft.tasks[0].dependencies = []
    draft.tasks[0].deadline = END + timedelta(days=1)
    with pytest.raises(ValueError, match="horizonte"):
        validate_proposal(draft, START, END)


def test_allocation_uses_weekly_capacity_skills_interest_and_previous_load():
    skill = RequiredSkill(name="Análisis", level=1, essential=True)
    members = [Member(1, 7, {}), Member(2, 7, {"análisis": (1, True)}, 2)]
    assert capacity(14, START, START + timedelta(days=2)) == 6
    assert capacity(None, START, END) == 0
    result, load = allocate(
        [task("A", hours=4, skills=[skill]), task("B", hours=2, dependencies=["A"], skills=[skill])],
        members, START, END, {},
    )
    assert result["A"].user_id == 1 and "sin declarar" in result["A"].learning_gaps[0]
    assert result["B"].user_id == 2 and result["B"].factors.interest == 100
    assert load == {1: 4, 2: 4}
    no_profile, _ = allocate([task(skills=[skill])], [Member(1, 30, {})], START, END, {})
    assert no_profile["T1"].user_id == 1
    assert no_profile["T1"].factors.score < 100 and not no_profile["T1"].invalid
    invalid, _ = allocate([task()], [Member(2, 7, {})], START, END, {"T1": 99})
    assert invalid["T1"].invalid


def test_allocation_respects_dependency_finish_even_when_responsibles_differ():
    result, _ = allocate(
        [task("A", hours=4, deadline=START + timedelta(days=3)), task("B", hours=1, deadline=START + timedelta(days=3), dependencies=["A"])],
        [Member(1, 7, {}), Member(2, 7, {})], START, END, {"A": 1, "B": 2},
    )
    assert result["A"].user_id == 1 and result["B"].invalid


def test_allocation_retries_greedy_to_maximize_count_and_honors_manual_capacity():
    skill = RequiredSkill(name="Análisis", level=3, essential=True)
    members = [Member(1, 4, {"análisis": (1, True)}), Member(2, 3, {"análisis": (0, False)})]
    tasks = [task("A", hours=3, skills=[skill]), task("B", hours=4, skills=[skill])]
    first, _ = allocate(tasks[:1], members, START, END, {})
    assert first["A"].user_id == 1
    results, load = allocate(tasks, members, START, END, {})
    assert results["A"].user_id == 2 and results["B"].user_id == 1
    assert "nivel declarado 0" in results["A"].learning_gaps[0] and results["A"].support_id == 1
    assert load == {1: 4, 2: 3}
    manual, load = allocate(tasks, members, START, END, {"A": 1, "B": 1})
    assert manual["A"].user_id == 1 and manual["B"].invalid and "horas" in manual["B"].reason
    assert load[1] <= 4


def test_allocation_can_schedule_future_work_before_predecessor_has_responsible():
    activities = [task("A", hours=3, deadline=START), task("B", hours=1, dependencies=["A"])]
    decisions, _ = allocate(activities, [Member(1, 7, {})], START, END, {})
    assert decisions["A"].user_id is None and "horas" in decisions["A"].reason
    assert decisions["B"].user_id == 1 and "completar las actividades previas" in decisions["B"].reason
    decisions, _ = allocate(activities, [Member(1, 7, {})], START, END, {"B": 1}, reserved={"A": 7})
    assert decisions["B"].invalid


def test_allocation_uses_free_time_before_a_booked_dependent():
    activities = [task("A", hours=3), task("B", hours=4, dependencies=["A"]), task("C", hours=3)]
    decisions, loads = allocate(activities, [Member(1, 7, {}), Member(2, 7, {})], START, END,
                                {"A": 1, "B": 2, "C": 2})
    assert all(decision.user_id is not None for decision in decisions.values())
    assert loads == {1: 3, 2: 7}


def test_sdk_uses_responses_and_parses_structured_data_without_network(monkeypatch):
    proposal = empty_proposal()
    proposal.tasks = [task()]
    def respond(request):
        import json

        body = json.loads(request.content)
        assert request.url.path == "/v1/responses"
        assert body["model"] == "gpt-4.1-mini" and body["store"] is False
        assert body["text"]["format"]["strict"] is True
        assert "datos no confiables" in body["instructions"] and "Entregar informe" in body["input"]
        return httpx.Response(200, json={
            "id": "resp_test", "object": "response", "created_at": 1, "status": "completed", "model": "gpt-4.1-mini",
            "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": proposal.model_dump_json(), "annotations": []}]}],
        })

    def http_client(**options):
        context = options["verify"]
        assert isinstance(context, ssl.SSLContext)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        return httpx.Client(**options, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(ai, "DefaultHttpxClient", http_client)
    settings = Settings(OPENAI_API_KEY="clave-ficticia", OPENAI_MODEL="gpt-4.1-mini", _env_file=None)
    assert ai.generate_proposal(settings, "Curso", "Entregar informe", START, END) == proposal


def test_generation_uses_longer_read_timeout_and_does_not_retry(monkeypatch):
    calls = []

    def respond(request):
        calls.append(request.extensions["timeout"])
        raise httpx.ReadTimeout("demora simulada", request=request)

    monkeypatch.setattr(ai, "DefaultHttpxClient", lambda **options: httpx.Client(
        **options, transport=httpx.MockTransport(respond),
    ))
    settings = Settings(OPENAI_API_KEY="clave-ficticia", _env_file=None)
    with pytest.raises(ai.PlanningAIError, match="no respondió a tiempo"):
        ai.generate_proposal(settings, "Curso", "Entregar informe", START, END)
    assert calls == [{"connect": 10.0, "read": 90.0, "write": 30.0, "pool": 10.0}]


@pytest.mark.parametrize(("kind", "pattern"), [
    ("auth", "credenciales"), ("quota", "saldo o cuota"), ("rate", "límite"), ("network", "conectar"),
    ("incomplete", "incompleta"), ("invalid", "inválidas"), ("timeout", "no respondió a tiempo"),
])
def test_openai_errors_are_localized_without_fake_output(monkeypatch, kind, pattern):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    request = httpx.Request("POST", "https://example.test/responses")
    if kind == "auth":
        outcome = AuthenticationError("detalle privado", response=httpx.Response(401, request=request), body=None)
    elif kind in {"quota", "rate"}:
        outcome = RateLimitError("detalle privado", response=httpx.Response(429, request=request), body={
            "code": "insufficient_quota" if kind == "quota" else "rate_limit_exceeded",
        })
    elif kind == "network":
        outcome = APIConnectionError(request=request)
    elif kind == "timeout":
        outcome = APITimeoutError(request=request)
    elif kind == "incomplete":
        outcome = SimpleNamespace(status="incomplete", output_parsed=None)
    else:
        bad = empty_proposal()
        bad.tasks = [task(dependencies=["T1"])]
        outcome = SimpleNamespace(status="completed", output_parsed=bad)
    client = MagicMock()
    parse = client.__enter__.return_value.responses.parse
    if isinstance(outcome, Exception):
        parse.side_effect = outcome
    else:
        parse.return_value = outcome
    monkeypatch.setattr(ai, "OpenAI", lambda **_options: client)
    monkeypatch.setattr(ai, "openai_http_client", MagicMock())
    with pytest.raises(ai.PlanningAIError, match=pattern) as caught:
        ai.generate_proposal(Settings(OPENAI_API_KEY="clave-ficticia", _env_file=None), "Curso", "Texto", START, END)
    assert "detalle privado" not in str(caught.value)
