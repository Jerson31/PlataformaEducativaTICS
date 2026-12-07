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

El workflow está en `.github/workflows/ci-cd.yml`. Se activa con un push a `CI/CD_pipeline_docker` o `CI/CD_pipeline_Docker`, con pull requests o al iniciarlo manualmente desde **GitHub → Actions**. El nombre que aparece en la terminal del proyecto es `CI/CD_pipeline_docker`.

### En cada push a esas ramas o pull request

1. Obtiene el código.
2. Configura Python 3.12.
3. Instala `requirements.txt`.
4. Ejecuta `python -m pytest`.
5. Construye la imagen Docker.

Si las pruebas fallan, la ejecución falla y no se publica la imagen.

### En un push a la rama principal

Después de pasar las pruebas, el workflow:

1. Publica la imagen en GitHub Container Registry (GHCR).
2. La etiqueta como `latest` y con el SHA del commit.
3. Muestra **“Despliegue simulado exitoso”** y el nombre de la imagen.

El último mensaje es demostrativo: **no despliega la aplicación en un servidor**. Para hacer despliegue automático real falta elegir y configurar un destino de hosting. La publicación a GHCR usa `GITHUB_TOKEN` y el permiso `packages: write` del workflow.

## Cómo hacer que se ejecute

El `docker compose up` local solo ejecuta Docker en tu equipo; no activa GitHub Actions. Para iniciar el pipeline, guarda los cambios en Git y súbelos a GitHub. Por ejemplo:

```powershell
git add Dockerfile .dockerignore compose.yaml .github/workflows/ci-cd.yml README.md DOCKER-CI-CD.md
git commit -m "Add Docker and CI/CD pipeline"
git push -u origin CI/CD_pipeline_docker
```

Ese push ejecuta pruebas y build. Al crear un pull request también se validan esos pasos. La publicación y el mensaje de despliegue simulado ocurren solamente cuando los cambios llegan a la rama principal.

No agregues `.env`, contraseñas, tokens de OpenAI o Telegram, archivos `.db` ni evidencias al commit.
