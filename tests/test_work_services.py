from base64 import b64decode
from io import BytesIO
import json
from types import SimpleNamespace

import httpx
from PIL import Image
from pydantic import ValidationError
import pytest

from app.config import Settings
from app.planning import ai
from app.work.files import read_file, storage_path, write_file
from app.work.review_ai import EvidenceAnalysis, analyze_evidence
from test_work_flows import make_image


CONTENT = {
    "summary": "Se observa un cuadro.", "relevance": "Es pertinente.",
    "findings": [{"number": 1, "status": "identificado", "justification": "El cuadro es visible."}],
    "missing": [], "recommendations": [], "recommendation": "cumple",
}


def test_shared_responses_client_receives_actual_image_and_validates_criteria(monkeypatch):
    received = []

    def response(request):
        body = json.loads(request.content)
        assert request.url.path == "/v1/responses" and body["store"] is False
        assert body["model"] == "gpt-4.1-mini" and body["text"]["format"]["strict"] is True
        text, visual = body["input"][0]["content"]
        assert text["type"] == "input_text" and "Criterio de ejemplo" in text["text"]
        assert "Descripción de mi aportación" in text["text"] and "datos no confiables" in body["instructions"]
        assert visual["type"] == "input_image" and visual["image_url"].startswith("data:image/jpeg;base64,")
        with Image.open(BytesIO(b64decode(visual["image_url"].split(",", 1)[1]))) as image:
            assert image.size == (60, 40)
            received.append(image.format)
        return httpx.Response(200, json={
            "id": "resp_demo", "object": "response", "created_at": 1, "status": "completed", "model": "gpt-4.1-mini",
            "output": [{"id": "msg_demo", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": json.dumps(CONTENT), "annotations": []}]}],
        })

    monkeypatch.setattr(ai, "DefaultHttpxClient", lambda **options: httpx.Client(
        **options, transport=httpx.MockTransport(response),
    ))
    activity = SimpleNamespace(description="Descripción", expected_evidence="Cuadro", criteria=[
        SimpleNamespace(description="Criterio de ejemplo"),
    ])
    evidence = SimpleNamespace(description="Descripción de mi aportación", content="")
    settings = Settings(OPENAI_API_KEY="clave-ficticia", OPENAI_MODEL="gpt-4.1-mini", _env_file=None)
    result = analyze_evidence(settings, activity, evidence, make_image())
    assert result.recommendation == "cumple" and received == ["JPEG"]
    activity.criteria.append(activity.criteria[0])
    with pytest.raises(ai.PlanningAIError, match="cada criterio"):
        analyze_evidence(settings, activity, evidence, make_image())
    with pytest.raises(ValidationError):
        EvidenceAnalysis.model_validate({**CONTENT, "recommendation": "20/20"})


def test_storage_rejects_outside_paths_and_detects_file_changes(tmp_path):
    key, digest = write_file(tmp_path, b"original")
    assert read_file(tmp_path, key, digest) == b"original"
    with pytest.raises(ValueError, match="no disponible"):
        storage_path(tmp_path, "../otro-archivo")
    (tmp_path / key).write_bytes(b"modificado")
    with pytest.raises(ValueError, match="integridad"):
        read_file(tmp_path, key, digest)
