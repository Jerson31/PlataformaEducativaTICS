# TeamProof AI

Plataforma académica para organizar trabajos grupales universitarios. La Fase 5 añade notificaciones y reporte de bloqueos por Telegram sobre el tablero y la revisión de evidencias existentes.

## Instalación en Windows (PowerShell)

Requiere Python 3.12. Si ya cuentas con un entorno virtual `.venv`, omite el primer comando. Ejecuta los comandos desde la raíz del proyecto:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

No sobrescribas un `.env` existente. En macOS o Linux usa `python3.12 -m venv .venv`, `.venv/bin/python` y `cp .env.example .env`. Si una versión anterior de pip no reconoce los certificados de Windows, reintenta con `-m pip install --use-feature=truststore -r requirements.txt`. No desactives la verificación TLS.

## Docker y CI/CD

La app usa SQLite, que no es un servidor independiente. Docker ejecuta FastAPI y conserva el archivo SQLite y las evidencias en el volumen persistente `teamproof_data`; no hace falta PostgreSQL ni otro servicio de base de datos. La primera ejecución crea una base nueva dentro del volumen y **no copia** un posible `teamproof.db` local.

Con Docker Desktop y Docker Compose instalados, desde la raíz del proyecto:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

En `.env`, establece `TEAMPROOF_SESSION_SECRET` con una clave aleatoria de al menos 32 caracteres para habilitar el inicio de sesión. Luego ejecuta:

```powershell
docker compose up --build -d
docker compose ps
```

Abre <http://127.0.0.1:8000>. La aplicación inicializa tablas y carreras al arrancar. Para cargar datos ficticios, define `TEAMPROOF_DEMO_PASSWORD` en `.env` y ejecuta `docker compose exec app python -m scripts.seed_demo`. Los registros y archivos sobreviven a `docker compose down` y a la reconstrucción de la imagen. **No ejecutes `docker compose down -v` si deseas conservarlos**: ese comando elimina también el volumen.

El workflow `.github/workflows/ci-cd.yml` ejecuta Pytest por áreas y construye la imagen Docker con cada push a `CI/CD_pipeline_docker` o a la rama principal, en pull requests y al iniciarlo manualmente. Cada área muestra `PASSED` o `FAILED` por caso, y Actions publica un resumen `EXITOSA`/`FALLIDA` por grupo. En la rama de prueba publica una imagen etiquetada con el nombre de esa rama y el SHA, sin reemplazar `latest`. En la rama principal publica además la etiqueta `latest` y ejecuta un job separado de **despliegue simulado**. Esa etapa solo muestra el mensaje de éxito y el nombre de la imagen; no conecta con un servidor ni despliega la aplicación. Para desplegarla automáticamente se debe configurar un destino de hosting. La publicación requiere que GitHub Actions tenga permiso de escritura de paquetes; el workflow usa `GITHUB_TOKEN` y no necesita guardar credenciales de GHCR.

## Configuración y base de datos

- `TEAMPROOF_SESSION_SECRET`: clave aleatoria privada de al menos 32 caracteres. Genera una con `.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"` y guarda el resultado en tu `.env` local. Sin una clave configurada, la portada funciona pero el inicio de sesión no se habilita.
- `TEAMPROOF_SECURE_COOKIES`: usa `false` solo para desarrollo local con HTTP; usa `true` cuando sirvas la aplicación mediante HTTPS.
- `TEAMPROOF_SQLITE_PATH`: ruta absoluta o relativa a la raíz, `teamproof.db` por defecto. La carpeta de destino debe existir.
- `TEAMPROOF_DEMO_PASSWORD`: contraseña local de 12 a 256 caracteres utilizada únicamente al crear la demostración. No hay una contraseña predefinida.

Para inicializar explícitamente las tablas y las dos carreras iniciales sin cargar usuarios ni proyectos:

```powershell
.\.venv\Scripts\python.exe -m scripts.initialize_db
```

Uvicorn ejecuta la misma inicialización al arrancar. Se crean las tablas y carreras que falten y, si la base usa el esquema inicial de la Fase 2, los proyectos existentes se migran a la modalidad académica. Conservan sus identificadores, equipos y datos asociados; no se cargan ejemplos automáticamente.

## Demostración (optativa)

1. Configura `TEAMPROOF_SESSION_SECRET` y elige `TEAMPROOF_DEMO_PASSWORD` en tu `.env`.
2. Ejecuta `.\.venv\Scripts\python.exe -m scripts.seed_demo`.
3. Inicia la aplicación y entra en <http://127.0.0.1:8000/iniciar-sesion> con uno de los correos siguientes y la contraseña que elegiste.

| Correo ficticio | Rol inicial |
| --- | --- |
| `docente@demo.teamproof.test` | Docente de ambos proyectos |
| `estudiante1@demo.teamproof.test` | Coordinador de Ingeniería de Sistemas |
| `estudiante2@demo.teamproof.test` | Integrante de Ingeniería de Sistemas |
| `estudiante3@demo.teamproof.test` | Coordinadora de Administración de Empresas |
| `estudiante4@demo.teamproof.test` | Integrante de Administración de Empresas |

El script crea dos proyectos y sus equipos, con competencias y perfiles ficticios señalados en la interfaz. Volver a ejecutarlo no duplica registros ni modifica cuentas, contraseñas o proyectos existentes. Cambiar la variable después de sembrar los datos no cambia las contraseñas guardadas. Para una demostración nueva e independiente, usa otro archivo SQLite.

Para crear una cuenta propia sin registro público, usa el comando de administración. La contraseña se pide sin mostrarla:

```powershell
.\.venv\Scripts\python.exe -m scripts.create_user --nombre "Docente local" --correo docente@example.test --rol docente
```

También puedes crear cuentas con `--rol estudiante` y especificar opcionalmente `--carrera "Ingeniería de Sistemas"`. Las contraseñas se almacenan con Argon2id.

## Ejecutar

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

- **Portada:** <http://127.0.0.1:8000/>.
- **Panel privado:** <http://127.0.0.1:8000/panel>.
- **Estado:** <http://127.0.0.1:8000/health>. Devuelve `{"status":"ok"}` cuando FastAPI responde; no comprueba dependencias externas.
- **API:** <http://127.0.0.1:8000/docs>.

La interfaz carga Bootstrap e Inter desde CDN cuando hay acceso a internet. Los estilos locales y las fuentes del sistema permiten usarla sin esas conexiones.

## Permisos y funcionalidades

- **Académico:** el docente crea, consulta y edita sus propios proyectos. Configura las indicaciones y competencias, habilita estudiantes, gestiona los equipos y designa a sus coordinadores. El coordinador solo puede añadir a su equipo estudiantes ya habilitados y sin equipo en ese proyecto.
- **Autónomo:** un estudiante selecciona **Crear proyecto** desde su panel. No requiere docente: se crea un equipo y se asigna al estudiante como coordinador. Puede configurar las indicaciones y competencias y añadir por correo a compañeros con cuenta de estudiante. Los demás integrantes pueden consultar el proyecto, no administrarlo.
- **En ambas modalidades:** la coordinación pertenece al equipo; una misma persona puede coordinar un proyecto y ser integrante en otro. El coordinador puede retirar integrantes no coordinadores y consultar la disponibilidad y la matriz de su equipo. Cada estudiante edita únicamente su propio perfil: horas semanales enteras (0–168), nivel por competencia (0–3) e interés de aprendizaje.

Un estudiante puede pertenecer a un solo equipo por proyecto. No se exige que los integrantes tengan la misma carrera del proyecto. El estado es informativo en esta fase. Los formularios privados verifican permisos y CSRF en el servidor. Al cerrar sesión se invalida también el registro de sesión en la base de datos.

No se incluyen registro público, recuperación de contraseña ni reportes. Los equipos autónomos podrán descargar sus reportes para compartirlos externamente con un docente en una fase posterior.

## Planificación (Fase 3)

En el `.env` local, configura `OPENAI_API_KEY` y, opcionalmente, `OPENAI_MODEL` (por defecto `gpt-4.1-mini`). Reinicia el servidor después de guardar. Sin clave, usa **Crear borrador manual**. No es necesario configurar OpenAI para ejecutar Pytest.

1. **Indicaciones.** Abre un proyecto y elige **Editar indicaciones o cargar PDF**. Puedes escribir el texto o extraerlo de un PDF. Corrige la vista previa y guárdala. Se conserva el texto y el nombre del documento, no el archivo. Los límites predeterminados son 10 MiB, 20 páginas y 12 000 caracteres de texto; los dos primeros se ajustan con `TEAMPROOF_PDF_MAX_MB` y `TEAMPROOF_PDF_MAX_PAGES`. No hay OCR: si el PDF está escaneado o excede el límite de texto, pega manualmente las indicaciones relevantes.
2. **Competencias.** Desde el equipo, abre **Planificación** y analiza las indicaciones o abre un borrador manual. Revisa, añade o corrige los nombres sugeridos. En proyectos académicos el docente confirma las competencias del catálogo compartido; el coordinador puede preparar y aprobar su propio plan cuando estén confirmadas. En proyectos autónomos confirma el estudiante creador. Las declaraciones existentes se conservan y los integrantes completan su perfil desde su equipo.
3. **Distribución.** Agrega o modifica actividades y elige **Calcular o recalcular distribución**. Revisa las fechas, el esfuerzo, la carga, los motivos de las actividades sin responsable y las puntuaciones. Puedes fijar un responsable manualmente; el cálculo conserva esa elección y señala si no es viable.
4. **Aprobación.** El docente responsable o el coordinador del equipo aprueba. Los responsables no viables bloquean la operación. Si alguna actividad queda sin responsable, la aprobación exige confirmarlo explícitamente. Cada aprobación incorpora un lote de actividades pendientes del equipo y un registro de quién aprobó y cuándo. Los borradores posteriores no reemplazan lo ya aprobado. La carga de actividades no completadas se reserva en cálculos posteriores. Un integrante con actividades iniciadas no puede retirarse hasta que concluya su revisión.

### OpenAI y formatos

El SDK oficial usa `responses.parse` y [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) con esquemas Pydantic. El prompt de sistema está separado del título y del texto no confiable que se envían como datos. Se envían esos dos campos y las fechas del horizonte, no miembros, perfiles ni credenciales. No se solicitan herramientas externas ni almacenamiento de la respuesta (`store=False`).

La respuesta separa resumen, requisitos, entregables, restricciones e información faltante de las competencias y tareas propuestas. Cada tarea lleva clave, título, descripción, competencias con nivel y carácter indispensable, prioridad, dificultad, horas, fechas, dependencias, evidencia sugerida y criterios. Se piden 4–15 actividades cuando las indicaciones lo permiten y se limita el borrador a 15. Antes de guardar se validan fechas, claves, nombres, referencias y ciclos. Una propuesta requiere revisión humana; no certifica autoría ni evalúa estudiantes.

El cliente usa un plazo de conexión de 10 segundos y de espera de lectura de 90 segundos. No reenvía automáticamente solicitudes: si OpenAI no responde a tiempo, puedes reintentar desde la interfaz. Un bloqueo temporal evita solicitudes duplicadas por equipo. Si OpenAI rechaza las credenciales, no hay cuota, se pierde la conexión o la salida no es válida, el borrador anterior no se reemplaza.

### Algoritmo de asignación

El horizonte va desde la fecha local del servidor hasta el vencimiento, ambos incluidos. Se proyecta una capacidad uniforme: `capacidad_total = horas_semanales × días_del_horizonte / 7`. El calendario recorre las tareas cuyos prerrequisitos ya se procesaron, por fecha ascendente, prioridad descendente y clave. Un candidato se evalúa solo si pertenece al equipo, tiene una declaración para cada nivel indispensable, alcanza esos niveles y dispone de tiempo entre el final de sus prerrequisitos y su vencimiento. El trabajo pendiente previo se reserva al comienzo del horizonte.

| Factor | Peso | Fórmula (0–100) |
| --- | --- | --- |
| Competencias | 40 % | Media de `min(1, nivel / mínimo)` × 100. Para un mínimo 0, una declaración vale 1; ausencia vale 0 como señal desconocida, no como declaración de nivel 0. Sin competencias requeridas: 100. |
| Disponibilidad | 25 % | `100 × (días hasta el vencimiento − instante de inicio viable) / días hasta el vencimiento`. Los días se cuentan desde el comienzo del horizonte. |
| Equilibrio | 25 % | `100 × max(0, 1 − horas acumuladas / capacidad_total)`. Incluye carga previa y decisiones de esta distribución. |
| Interés | 10 % | `100 × competencias requeridas con interés declarado / competencias requeridas`. Si no hay competencias, 0. |

Se elige la mayor suma ponderada; los empates se resuelven por ID de usuario. El algoritmo informa si no hay un candidato viable y puede sugerir un compañero con mejor ajuste parcial, sin asignarlo automáticamente. Es una heurística determinista, no una optimización global. No modela días libres ni horarios individuales y la reserva de carga previa es conservadora.

## Tablero y evidencias (Fase 4)

1. Aprueba un plan con una actividad asignada. Abre el equipo y elige **Tablero de actividades**. El tablero agrupa por estado e incluye **Mis actividades** y filtros de responsable y estado. Señala actividades vencidas y aquellas que vencen dentro de tres días.
2. Entra con la cuenta responsable, abre la actividad e inicia el trabajo. Los prerrequisitos deben estar completados. Registra un avance, dificultades o solicitud de apoyo. Puedes comunicar y resolver un bloqueo; la resolución devuelve la actividad a **En progreso**.
3. Presenta una evidencia como archivo **JPG/JPEG, PNG, PDF o DOCX**, texto o enlace **HTTPS**. Cada entrega crea una versión sin borrar el historial y mueve la actividad a **En revisión**. Un enlace nunca se abre ni descarga desde el servidor. Si una nueva versión reemplaza a otra todavía pendiente, solo la nueva se puede revisar.
4. Opcionalmente, pulsa **Analizar evidencia**. El servicio compartido de OpenAI usa el modelo de `OPENAI_MODEL` y Structured Outputs. [GPT‑4.1 mini](https://developers.openai.com/api/docs/models/gpt-4.1-mini) admite imágenes y salida estructurada. Se envían los criterios, la descripción y el contenido: las imágenes se envían como [entrada visual](https://developers.openai.com/api/docs/guides/images-vision), y PDF/DOCX como texto extraído. Los elementos visuales dentro de documentos requieren revisión humana. Si cambias de modelo debe admitir las dos capacidades. Si OpenAI falla o no está configurado, el análisis queda explícitamente sin realizar y la revisión humana sigue disponible.
5. Entra con el docente responsable, el coordinador elegible o un compañero designado por el docente/coordinador para esa versión. El autor y el responsable no pueden revisar. Si un coordinador autónomo presenta su propia contribución, debe designar a otro integrante. Si la decisión contradice la recomendación de IA, registra una justificación. Aprobar completa la actividad; solicitar corrección reabre la entrega. El detalle conserva los avances, bloqueos, decisiones y acontecimientos.

Los archivos originales se guardan fuera de los estáticos, en `TEAMPROOF_EVIDENCE_DIR` (por defecto `data/evidence`). Usa un directorio privado y respáldalo junto con SQLite. El límite inicial por archivo es 10 MiB, ajustable con `TEAMPROOF_EVIDENCE_MAX_MB`; las imágenes aceptan hasta 20 megapíxeles. El límite de páginas de PDF es el configurado para indicaciones. Los documentos sin texto o que exceden el límite de extracción quedan para revisión humana. Las descargas pasan por una ruta autenticada, validan equipo y actividad y comprueban SHA‑256. Ese hash solo registra integridad; no acredita autoría ni detecta plagio.

No hay arrastre de columnas ni reasignación desde el tablero. Las actividades sin responsable siguen visibles como tales; para probar el flujo de trabajo, asigna responsable al aprobar el plan. No se asignan notas académicas.

## Telegram y recordatorios (Fase 5)

1. Crea un bot con [BotFather](https://t.me/BotFather). En el `.env` local coloca su token en `TELEGRAM_BOT_TOKEN` y su nombre sin `@` en `TELEGRAM_BOT_USERNAME`.
2. Configura `TEAMPROOF_INTERNAL_API_KEY` con una clave aleatoria independiente, de al menos 32 caracteres. Puedes generarla con `.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"`. Configura `TEAMPROOF_INTERNAL_API_URL=http://127.0.0.1:8000` para la ejecución local. Fuera de loopback usa HTTPS. El bot y Uvicorn leen la misma configuración.
3. Ejecuta Uvicorn en la **primera terminal** y el bot en la **segunda**, ambas desde la raíz:

```powershell
# Terminal 1
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload

# Terminal 2
.\.venv\Scripts\python.exe -m app.messaging.bot
```

El bot hace long polling: no necesita webhook, servidor público ni dominio. Mantén una sola instancia de polling para el mismo token. Sin configurar Telegram, la aplicación web sigue funcionando.

En la web, abre **Telegram → Vincular cuenta → Abrir Telegram**. Inicia el bot en el chat privado dentro de 10 minutos. El enlace solo se usa una vez y generar otro invalida el anterior. Regresa a la web y pulsa **Actualizar estado**. No hay que enviar contraseñas al bot.

- `/start` da la bienvenida o completa la vinculación con el enlace; `/ayuda` muestra los comandos.
- `/tareas` lista las actividades asignadas y `/pendientes` excluye las completadas. Se muestran hasta 20; la lista completa está en la web.
- `/bloqueo` pide elegir una actividad propia en progreso, describir la dificultad y escribir **confirmar**. `/cancelar` descarta la operación. El bloqueo y su historial se guardan como si se reportaran desde la web.

El ciclo de avisos se ejecuta cada `TELEGRAM_REMINDER_INTERVAL_SECONDS` (60 segundos por defecto). Cada actividad con destinatario vinculado tiene como máximo un aviso en las 24 horas anteriores al vencimiento y otro al vencer, siempre que no esté completada. Una fecha límite sin hora incluye todo ese día en **America/Lima**; vence a las 00:00 del día siguiente. El perfil presenta los horarios en Lima. Un bloqueo avisa al coordinador y una revisión humana avisa al responsable, si están vinculados.

Para una demostración, deja Uvicorn abierto y ejecuta en otra terminal el mismo ciclo de inmediato. **Este comando envía mensajes reales a las cuentas vinculadas que tengan avisos pendientes**:

```powershell
.\.venv\Scripts\python.exe -m app.messaging.bot --recordatorios-ahora
```

SQLite registra el estado y la clave de deduplicación. Se permiten hasta tres intentos por aviso. Desvincular cancela los avisos pendientes y no borra el historial; no puede retirar un mensaje en tránsito o ya entregado. Si el bot falla después de enviar y antes de confirmar la entrega en SQLite, excepcionalmente puede duplicarse el mensaje al reintentar. Las pruebas simulan Telegram y no envían mensajes.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Las pruebas usan SQLite y almacenamiento temporal. Cubren las fases previas, las transiciones, el acceso a los archivos, las revisiones y el transporte multimodal simulado. No consumen la API ni escriben en la base de desarrollo.

## Organización

- [app/](./app/): rutas, autenticación, modelos, configuración y persistencia.
- [app/templates/](./app/templates/) y [app/static/](./app/static/): interfaz en español y estilos.
- [scripts/](./scripts/): inicialización, demostración y alta local de cuentas.
- [tests/](./tests/): pruebas automatizadas.
- [AGENTS.md](./AGENTS.md): lineamientos permanentes.
