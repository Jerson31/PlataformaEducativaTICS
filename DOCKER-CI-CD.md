# Docker y pipeline CI/CD

Este documento describe cómo ejecutar TeamProof AI con Docker y qué hace el workflow de GitHub Actions.

## Arquitectura local

- Docker ejecuta la aplicación FastAPI en el contenedor `app`.
- SQLite no es un servidor ni requiere otro contenedor: es el archivo `/data/teamproof.db`.
- El volumen Docker `teamproof_data` conserva la base SQLite y los archivos de evidencias en `/data/evidence`.
- La aplicación inicializa las tablas y las carreras iniciales al arrancar.
- El puerto se publica solo en el equipo local: <http://127.0.0.1:8000>.

La primera ejecución crea una base nueva dentro del volumen. No importa automáticamente un archivo `teamproof.db` que exista en el equipo.

## Ejecutar en Windows

Requisitos: Docker Desktop con Docker Compose y el repositorio descargado.

Desde PowerShell, en la raíz del proyecto:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Configura `TEAMPROOF_SESSION_SECRET` en `.env` con una clave aleatoria de al menos 32 caracteres para habilitar el inicio de sesión. Puedes generarla con:

```powershell
py -3.12 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Guarda el resultado en `.env` y mantenlo privado. No subas ese archivo a GitHub.

Construye la imagen y arranca la aplicación:

```powershell
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/health
```

`/health` debe devolver `status: ok`. Para revisar los registros de inicio:

```powershell
docker compose logs --tail 100 app
```

Para apagar los contenedores sin borrar la base ni las evidencias:

```powershell
docker compose down
```

**No ejecutes `docker compose down -v` si quieres conservar los datos:** la opción `-v` elimina el volumen persistente.

### Cargar datos de demostración

La aplicación inicia con las carreras iniciales, pero sin usuarios ni proyectos de ejemplo. Define `TEAMPROOF_DEMO_PASSWORD` en `.env` con una contraseña de 12 a 256 caracteres. Si cambiaste `.env` después de arrancar, recrea el contenedor para actualizar su entorno:

```powershell
docker compose up -d --force-recreate app
docker compose exec app python -m scripts.seed_demo
```

El comando carga cuentas y proyectos ficticios para probar la aplicación. La contraseña configurada se usa para las cuentas demo.

## Pipeline de GitHub Actions

El workflow está en `.github/workflows/ci-cd.yml`. Se activa con un push a `CI/CD_pipeline_docker` o a la rama principal, con pull requests o al iniciarlo manualmente desde **GitHub → Actions**. El nombre exacto de la rama de prueba es `CI/CD_pipeline_docker`.

### En cada push a esas ramas o pull request

1. Obtiene el código.
2. Configura Python 3.12.
3. Instala `requirements.txt`.
4. Ejecuta Pytest en grupos separados para que cada area tenga su propio resultado.
5. Construye la imagen Docker.

Si las pruebas fallan, la ejecución falla y no se publica la imagen.

### Leer el resultado de las pruebas

En GitHub abre **Actions → ejecución más reciente → Pruebas y build Docker**. Encontrarás un paso por área, por ejemplo **“Prueba: usuarios, autenticación y permisos”**. Cada paso muestra los casos concretos con su resultado, como `test_provision_local_user_without_demo_data PASSED`. Si falla un caso, aparece `FAILED` con un traceback corto.

Al final, **“Resumen de resultados por área”** añade una tabla al resumen de la ejecución:

| Area probada | Resultado |
| --- | --- |
| Usuarios, autenticacion y permisos | EXITOSA o FALLIDA |
| Aplicacion, salud, SQLite y migracion | EXITOSA o FALLIDA |
| Planificacion, PDF e IA | EXITOSA o FALLIDA |
| Tablero, evidencias y archivos | EXITOSA o FALLIDA |
| Telegram, permisos y recordatorios | EXITOSA o FALLIDA |

Las áreas restantes se ejecutan aunque una falle, para que puedas ver el estado de todas. Si alguna aparece `FALLIDA`, el resumen marca el job como fallido y Docker no construye ni publica la imagen.

Los casos existentes se agrupan en estos archivos:

| Archivo | Qué comprueba |
| --- | --- |
| `tests/test_app.py` | Portada, endpoint de salud e inicialización/persistencia de SQLite. |
| `tests/test_academic_flows.py` | Inicio de sesión, permisos, proyectos, equipos y perfiles académicos/autónomos. |
| `tests/test_planning_flows.py` y `tests/test_planning_services.py` | Planificación manual y con IA simulada, validaciones, PDF, fechas, competencias, dependencias y asignación. |
| `tests/test_work_flows.py` y `tests/test_work_services.py` | Tablero, bloqueos, carga y versiones de evidencias, almacenamiento y revisión asistida por IA. |
| `tests/test_telegram.py` | Vinculación y permisos, recordatorios, deduplicación, reintentos y errores simulados del bot. |
| `tests/test_project_migration.py` | Migración del esquema anterior sin perder datos relacionados. |

Las pruebas no necesitan credenciales reales de OpenAI o Telegram; las integraciones externas se simulan.

### Publicación después de pruebas exitosas

Después de pasar las pruebas, un push a `CI/CD_pipeline_docker` publica una imagen de prueba en GHCR con una etiqueta basada en la rama y otra con el SHA del commit. No reemplaza `latest`. Un push a la rama principal publica esas etiquetas y además actualiza `latest`. El workflow:

1. Publica la imagen en GitHub Container Registry (GHCR).
2. Informa la rama y las etiquetas publicadas.
3. En la rama principal, ejecuta el job independiente **“Despliegue simulado”** y muestra **“Despliegue simulado exitoso”**.

La rama de prueba publica su imagen etiquetada con la rama y el SHA, sin reemplazar `latest`; no ejecuta el job de despliegue simulado. Ese job depende de que la publicación de la rama principal termine correctamente. El mensaje es demostrativo: **no despliega la aplicación en un servidor**. Para hacer despliegue automático real falta elegir y configurar un destino de hosting. La publicación a GHCR usa `GITHUB_TOKEN` y el permiso `packages: write` del workflow.

## Cómo hacer que se ejecute

El `docker compose up` local solo ejecuta Docker en tu equipo; no activa GitHub Actions. Para iniciar el pipeline, guarda los cambios en Git y súbelos a GitHub. Por ejemplo:

```powershell
git add Dockerfile .dockerignore compose.yaml .github/workflows/ci-cd.yml README.md DOCKER-CI-CD.md
git commit -m "Add Docker and CI/CD pipeline"
git push -u origin CI/CD_pipeline_docker
```

Ese push ejecuta pruebas, build y publica una imagen de prueba. Al crear un pull request también se validan las pruebas y el build, sin publicar imagen. Cuando los cambios llegan a la rama principal, se publica `latest` y aparece el job **“Despliegue simulado”**.

No agregues `.env`, contraseñas, tokens de OpenAI o Telegram, archivos `.db` ni evidencias al commit.
