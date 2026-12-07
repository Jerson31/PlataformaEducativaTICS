from pathlib import PurePosixPath
from threading import Lock

import pymupdf

from app.planning.schema import INSTRUCTIONS_LIMIT

PDF_LOCK = Lock()


class NoExtractableText(ValueError):
    pass


class TextExtractionLimit(ValueError):
    pass


def clean_filename(filename: str) -> str:
    name = PurePosixPath(filename.replace("\\", "/")).name
    return "".join(character for character in name if character.isprintable()).strip()[:180]


def extract_text(filename: str, content: bytes, *, max_bytes: int, max_pages: int) -> str:
    if len(content) > max_bytes:
        raise ValueError("El PDF supera el límite de tamaño configurado.")
    if not filename.lower().endswith(".pdf") or not content.startswith(b"%PDF-"):
        raise ValueError("Selecciona un archivo PDF válido.")
    try:
        # PyMuPDF no admite llamadas concurrentes desde varios hilos.
        with PDF_LOCK, pymupdf.open(stream=content, filetype="pdf") as document:
            if not document.is_pdf or document.is_repaired or document.needs_pass or not document.page_count:
                raise ValueError("El PDF está dañado, vacío o protegido con contraseña.")
            if document.page_count > max_pages:
                raise ValueError(f"El PDF supera el límite de {max_pages} páginas.")
            chunks = []
            text_length = 0
            for page in document:
                page_text = page.get_text(sort=True).strip()
                if page_text:
                    text_length += len(page_text) + bool(chunks)
                    if text_length > INSTRUCTIONS_LIMIT:
                        raise TextExtractionLimit(f"El PDF contiene más de {INSTRUCTIONS_LIMIT} caracteres. Pega manualmente las indicaciones relevantes.")
                    chunks.append(page_text)
    except (pymupdf.FileDataError, RuntimeError) as error:
        raise ValueError("No se pudo leer el PDF. Comprueba que el archivo esté íntegro.") from error
    if not chunks:
        raise NoExtractableText("El PDF no contiene texto extraíble. Introduce las indicaciones manualmente.")
    return "\n".join(chunks)
