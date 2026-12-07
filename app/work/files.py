from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
from urllib.parse import urlsplit
from uuid import uuid4
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from docx import Document
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError
from PIL import Image, ImageOps, UnidentifiedImageError

from app.planning.pdf_input import NoExtractableText, TextExtractionLimit, clean_filename, extract_text

MAX_TEXT = 12_000
MAX_IMAGE_PIXELS = 20_000_000


@dataclass(frozen=True)
class ValidatedFile:
    kind: str
    filename: str
    media_type: str
    content: str = ""
    note: str | None = None


def validate_link(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None or
                parsed.password is not None or "\\" in value or any(c.isspace() or not c.isprintable() for c in value)):
            raise ValueError
        _ = parsed.port
    except ValueError as error:
        raise ValueError("Introduce un enlace HTTPS válido, sin credenciales.") from error
    return value


def image_file(data: bytes, expected: str | None = None, *, for_ai: bool = False) -> bytes | None:
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
            if expected and image.format != expected:
                raise ValueError("La extensión no coincide con el contenido de la imagen.")
            if image.width * image.height > MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1:
                raise ValueError("La imagen debe ser fija y no superar 20 megapíxeles.")
            image.load()
            if for_ai:
                preview = ImageOps.exif_transpose(image)
                preview.thumbnail((2048, 2048))
                with BytesIO() as output:
                    preview.convert("RGB").save(output, format="JPEG", quality=88)
                    return output.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise ValueError("La imagen no es válida o no se puede leer.") from error
    return None


def docx_text(data: bytes) -> tuple[str, str | None]:
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError("El archivo no es un documento DOCX válido.")
    try:
        with ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            names = {entry.filename for entry in members}
            if (len(members) > 1000 or len(names) != len(members)
                    or sum(entry.file_size for entry in members) > 50 * 1024 * 1024
                    or any(entry.flag_bits & 1 for entry in members)):
                raise ValueError("El DOCX está protegido o excede los límites del documento.")
            if not {"[Content_Types].xml", "word/document.xml"} <= names:
                raise ValueError("El archivo no es un documento DOCX válido.")
        try:
            doc = Document(BytesIO(data))
        except ValueError as error:
            raise ValueError("El archivo no es un documento DOCX válido.") from error
        paragraphs = ("".join(node.text or "" for node in element.iter(qn("w:t")))
                      for element in doc.element.body.iter(qn("w:p")))
        content = "\n".join(part for part in paragraphs if part.strip())
    except (BadZipFile, CompressionError, KeyError, OSError, RuntimeError, NotImplementedError, XMLSyntaxError) as error:
        raise ValueError("No se pudo leer el documento DOCX.") from error
    return document_text(content)


def document_text(content: str) -> tuple[str, str | None]:
    if not content.strip():
        return "", "El documento no tiene texto extraíble. Requiere revisión humana."
    if len(content) > MAX_TEXT:
        return "", "El documento excede el límite de texto para IA. Requiere revisión humana."
    return content, "El análisis solo considera el texto; revisa manualmente los elementos visuales."


def validate_file(filename: str, data: bytes, *, limit: int, max_pages: int) -> ValidatedFile:
    if len(data) > limit:
        raise ValueError("El archivo supera el límite de tamaño configurado.")
    extension = Path(filename).suffix.lower()
    name = clean_filename(filename)
    if extension in {".jpg", ".jpeg", ".png"}:
        format_name = "PNG" if extension == ".png" else "JPEG"
        image_file(data, format_name)
        return ValidatedFile("imagen", name, f"image/{format_name.lower()}")
    if extension == ".pdf":
        try:
            content, note = document_text(extract_text(filename, data, max_bytes=limit, max_pages=max_pages))
        except NoExtractableText:
            content, note = document_text("")
        except TextExtractionLimit:
            content, note = "", "El documento excede el límite de texto para IA. Requiere revisión humana."
        return ValidatedFile("pdf", name, "application/pdf", content, note)
    if extension == ".docx":
        content, note = docx_text(data)
        return ValidatedFile("docx", name, "application/vnd.openxmlformats-officedocument.wordprocessingml.document", content, note)
    raise ValueError("Usa un archivo JPG, JPEG, PNG, PDF o DOCX.")


def storage_path(root: Path, key: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise ValueError("Archivo no disponible.")
    path = root / key
    if path.is_symlink() or path.resolve().parent != root.resolve():
        raise ValueError("Archivo no disponible.")
    return path


def write_file(root: Path, data: bytes) -> tuple[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    key = uuid4().hex
    path = storage_path(root, key)
    stream = path.open("xb")
    try:
        with stream:
            stream.write(data)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return key, sha256(data).hexdigest()


def read_file(root: Path, key: str, expected_hash: str) -> bytes:
    upper_limit = 30 * 1024 * 1024
    with storage_path(root, key).open("rb") as stream:
        data = stream.read(upper_limit + 1)
    if len(data) > upper_limit or sha256(data).hexdigest() != expected_hash:
        raise ValueError("No se pudo comprobar la integridad del archivo.")
    return data
