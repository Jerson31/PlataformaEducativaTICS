import asyncio
from datetime import date, timedelta
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

from pydantic import SecretStr
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from telegram.error import Forbidden, RetryAfter

from app.messaging import accounts, routes
from app.messaging.bot import InternalError, blocker_message, deliver_once
from app.messaging.delivery import deadline_utc, local_time
from app.messaging.models import LinkToken, Notification, TelegramAccount
from app.planning.models import Activity
from app.work.models import Blocker, WorkEvent, WorkState
from test_academic_flows import STUDENT_EMAILS, TEACHER_EMAIL, academic_app, client, dataset, sign_in, submit
from test_work_flows import approve_work, change_user, latest_evidence, text_evidence

SECRET = "una-clave-ficticia-exclusiva-para-pruebas"
HEADER = {"Authorization": f"Bearer {SECRET}"}
ROOT = "/interno/telegram"
COORD = {"telegram_id": 901, "chat_id": 901, "chat_type": "private"}
STUDENT = {"telegram_id": 902, "chat_id": 902, "chat_type": "private"}


@pytest.fixture
def telegram_app(academic_app):
    application, ids = academic_app
    application.state.settings = application.state.settings.model_copy(update={
        "telegram_bot_token": SecretStr("token-de-pruebas"),
        "telegram_bot_username": "TeamProof_TestBot",
        "internal_api_key": SecretStr(SECRET),
    })
    return application, ids


def api(client, action, data=None):
    return client.post(f"{ROOT}/{action}", headers=HEADER, json=data)


def link_token(client):
    result = submit(client, "/perfil/telegram/vincular")
    assert result.status_code == 200
    return re.search(r'https://t.me/TeamProof_TestBot\?start=([A-Za-z0-9_-]+)', result.text).group(1)


def link(client, identity):
    return api(client, "vincular", {**identity, "token": link_token(client)})


def test_token_is_private_hashed_expiring_single_use_and_identity_is_unique(client, telegram_app):
    application, ids = telegram_app
    assert client.get("/perfil/telegram", follow_redirects=False).status_code == 303
    assert client.post(f"{ROOT}/tareas", json=STUDENT).status_code == 401
    assert "set-cookie" not in client.post(f"{ROOT}/tareas", json=STUDENT).headers
    assert sign_in(client, STUDENT_EMAILS[1]).status_code == 303
    original = link_token(client)
    token = link_token(client)
    assert api(client, "vincular", {**STUDENT, "token": original}).status_code == 400
    with Session(application.state.db_engine) as database:
        stored = database.get(LinkToken, ids["student2"])
        assert stored.digest == accounts.digest(token) and stored.digest != token
        stored.expires_at = accounts.utc_now() - timedelta(seconds=1)
        database.commit()
    assert api(client, "vincular", {**STUDENT, "token": token}).status_code == 400
    token = link_token(client)
    assert api(client, "vincular", {**STUDENT, "chat_type": "group", "token": token}).status_code == 422
    assert api(client, "vincular", {**STUDENT, "token": token}).status_code == 200
    assert api(client, "vincular", {**STUDENT, "token": token}).status_code == 400
    assert "Cuenta vinculada" in client.get("/perfil/telegram").text
    change_user(client, STUDENT_EMAILS[0])
    assert link(client, STUDENT).status_code == 409
    change_user(client, STUDENT_EMAILS[1])
    assert submit(client, "/perfil/telegram/desvincular").status_code == 303
    assert api(client, "tareas", STUDENT).status_code == 403
    with Session(application.state.db_engine) as database:
        assert database.get(TelegramAccount, ids["student2"]) is None
        assert database.get(LinkToken, ids["student2"]) is None


@pytest.fixture
def assigned(client, telegram_app):
    application, ids = telegram_app
    assert sign_in(client, TEACHER_EMAIL).status_code == 303
    (activity,) = approve_work(client, application.state.db_engine, ids["team"], ids["student2"])
    change_user(client, STUDENT_EMAILS[0])
    assert link(client, COORD).status_code == 200
    change_user(client, STUDENT_EMAILS[1])
    assert link(client, STUDENT).status_code == 200
    return application, ids, activity, int(activity.rsplit("/", 1)[-1])


def test_bot_tasks_blocker_permissions_and_real_work_history(client, assigned):
    application, ids, activity, activity_id = assigned
    assert api(client, "tareas", {**STUDENT, "chat_id": 987}).status_code == 403
    assert api(client, "tareas", COORD).json()["tasks"] == []
    own = api(client, "tareas", {**STUDENT, "mode": "pendientes"}).json()["tasks"]
    assert [task["id"] for task in own] == [activity_id]
    block = {**STUDENT, "activity_id": activity_id, "description": "Faltan datos."}
    assert api(client, "bloqueos", {**block, **COORD}).status_code == 403
    assert api(client, "bloqueos", block).status_code == 409
    assert submit(client, f"{activity}/iniciar").status_code == 303
    assert api(client, "tareas", {**STUDENT, "mode": "bloqueables"}).json()["tasks"][0]["id"] == activity_id
    assert api(client, "bloqueos", block).status_code == 200
    assert api(client, "bloqueos", block).status_code == 409
    with Session(application.state.db_engine) as database:
        assert database.get(Activity, activity_id).status == WorkState.BLOCKED
        assert database.scalar(select(Blocker)).team_id == ids["team"]
        assert database.scalar(select(WorkEvent).filter_by(kind="bloqueo")).actor_id == ids["student2"]
        notification = database.scalar(select(Notification).filter_by(kind="bloqueo"))
        assert notification.recipient_id == ids["student1"]
    assert "Faltan datos." in client.get(activity).text
    assert submit(client, f"{activity}/resolver", {"solution": "Se repusieron los datos."}).status_code == 303
    assert text_evidence(client, activity).status_code == 303
    evidence = latest_evidence(application, activity)
    change_user(client, STUDENT_EMAILS[0])
    assert submit(client, f"{activity}/evidencias/{evidence.id}/revisar",
                  {"decision": "corregir", "observation": "Añade fuentes."}).status_code == 303
    change_user(client, STUDENT_EMAILS[1])
    assert text_evidence(client, activity).status_code == 303
    evidence = latest_evidence(application, activity)
    change_user(client, TEACHER_EMAIL)
    assert submit(client, f"{activity}/evidencias/{evidence.id}/revisar",
                  {"decision": "aprobar", "observation": "Cumple."}).status_code == 303
    assert api(client, "tareas", {**STUDENT, "mode": "pendientes"}).json()["tasks"] == []
    with Session(application.state.db_engine) as database:
        assert database.scalars(select(Notification.kind).where(Notification.recipient_id == ids["student2"])).all() == [
            "correccion", "aprobada",
        ]


def test_due_reminders_now_dedup_retries_cancellation_and_lima(client, assigned, monkeypatch):
    application, ids, _, activity_id = assigned
    day = date.today() + timedelta(days=1)
    due = deadline_utc(day)
    assert local_time(due - timedelta(minutes=1)) == f"{day:%d/%m/%Y} 23:59"
    with Session(application.state.db_engine) as database:
        database.get(Activity, activity_id).deadline = day
        database.commit()
    clock = [due - timedelta(hours=25)]
    monkeypatch.setattr(routes, "utc_now", lambda: clock[0])
    claim = lambda: api(client, "notificaciones/reclamar").json()["notifications"]
    assert claim() == []
    clock[0] = due - timedelta(hours=24)
    (item,) = claim()
    assert "próximas 24 horas" in item["text"] and item["chat_id"] == STUDENT["chat_id"]
    assert claim() == []
    result = {"id": item["id"], "claim": item["claim"], "outcome": "reintento", "retry_after": 45}
    assert api(client, "notificaciones/resultado", result).status_code == 200
    assert claim() == []
    clock[0] += timedelta(seconds=45)
    (retry,) = claim()
    assert retry["id"] == item["id"] and retry["claim"] != item["claim"]
    assert api(client, "notificaciones/resultado", result).status_code == 409
    assert api(client, "notificaciones/resultado", {"id": retry["id"], "claim": retry["claim"], "outcome": "enviada"}).status_code == 200
    clock[0] = due
    (late,) = claim()
    assert "vencida" in late["text"] and late["id"] != retry["id"]
    assert submit(client, "/perfil/telegram/desvincular").status_code == 303
    assert api(client, "notificaciones/resultado", {"id": late["id"], "claim": late["claim"], "outcome": "enviada"}).status_code == 409
    assert claim() == []
    with Session(application.state.db_engine) as database:
        records = database.scalars(select(Notification).order_by(Notification.id)).all()
        assert [record.status for record in records] == ["enviada", "cancelada"]
        assert all(record.recipient_id == ids["student2"] for record in records)
    assert "Enviada" in client.get("/perfil/telegram").text


def test_worker_maps_telegram_errors_without_leaking_details(monkeypatch):
    monkeypatch.setenv("PTB_TIMEDELTA", "true")
    claimed = [{"id": i, "chat_id": i, "claim": str(i), "text": "Aviso"} for i in range(1, 4)]
    service = SimpleNamespace(post=AsyncMock(side_effect=[{"notifications": claimed}, {}, {}, {}]))
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=[None, RetryAfter(20), Forbidden("secreto")]))
    assert asyncio.run(deliver_once(bot, service)) == (1, 2)
    results = [call.args[1] for call in service.post.await_args_list[1:]]
    assert [(item["outcome"], item["retry_after"]) for item in results] == [
        ("enviada", 0), ("reintento", 20), ("fallida", 0),
    ]
    assert "secreto" not in str(results)
    service.post = AsyncMock(side_effect=InternalError("detalle privado"))
    assert asyncio.run(deliver_once(bot, service)) == (0, 1)


def test_bot_requires_explicit_confirmation_before_mutation():
    service = SimpleNamespace(post=AsyncMock())
    context = SimpleNamespace(bot_data={"service": service})
    context.user_data = {"blocker": {"options": [7], "expires": float("inf")}}
    message = SimpleNamespace(reply_text=AsyncMock())
    update = SimpleNamespace(
        message=message, effective_user=SimpleNamespace(id=902), effective_chat=SimpleNamespace(id=902),
    )
    for reply in ("1", "No encontré el documento."):
        message.text = reply
        asyncio.run(blocker_message(update, context))
    service.post.assert_not_called()
    message.text = "confirmar"
    asyncio.run(blocker_message(update, context))
    service.post.assert_awaited_once_with("bloqueos", {
        **STUDENT, "activity_id": 7, "description": "No encontré el documento.",
    })
    assert "blocker" not in context.user_data


def test_web_remains_available_without_telegram(client, academic_app):
    application, _ = academic_app
    application.state.settings = application.state.settings.model_copy(update={"telegram_bot_token": None})
    assert client.get("/health").json() == {"status": "ok"}
    assert api(client, "notificaciones/reclamar").status_code == 503
    assert sign_in(client, STUDENT_EMAILS[0]).status_code == 303
    assert "Telegram no está configurado" in client.get("/perfil/telegram").text
    assert submit(client, "/perfil/telegram/vincular").status_code == 503
