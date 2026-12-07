# TeamProof AI

Plataforma académica para organizar trabajos grupales universitarios. La fase 1 incluye la página de bienvenida, la comprobación del estado de la aplicación y la configuración de SQLite. No incluye autenticación, gestión de proyectos, IA, asignación de tareas, Telegram ni revisión de evidencias.

## Ejecutar en Windows (PowerShell)

Requiere Python 3.12. Si ya cuentas con un entorno virtual `.venv`, omite el primer comando. Ejecuta los comandos desde la raíz del proyecto:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

En macOS o Linux, crea el entorno con `python3.12 -m venv .venv` y usa `.venv/bin/python` en lugar de `.\.venv\Scripts\python.exe`.

- **Inicio:** <http://127.0.0.1:8000/>.
- **Estado:** <http://127.0.0.1:8000/health>. Devuelve HTTP 200 y `{"status":"ok"}` si FastAPI responde; no comprueba SQLite ni servicios externos.
- **API:** <http://127.0.0.1:8000/docs>.

## Configuración local

No necesitas credenciales ni un archivo `.env` para iniciar esta fase. Para cambiar la ubicación de la base de datos, ejecuta `Copy-Item .env.example .env` y modifica `TEAMPROOF_SQLITE_PATH`. La ruta predeterminada es `teamproof.db` en la raíz del proyecto. Si eliges otra ruta, su carpeta debe existir. No se crean tablas ni se escribe una base de datos hasta que se use una conexión.

La interfaz carga Bootstrap e Inter desde CDN cuando hay acceso a internet. Los estilos locales y las fuentes del sistema mantienen la página usable sin esas conexiones.

## Pruebas

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Las pruebas comprueban la página, su hoja de estilos, el endpoint de estado y una conexión SQLite con un archivo temporal.

## Organización

- [app/](./app/): punto de entrada de FastAPI, rutas, configuración y conexión SQLite.
- [app/templates/](./app/templates/) y [app/static/](./app/static/): interfaz en español, estilos e icono.
- [tests/](./tests/): pruebas automatizadas.
- [AGENTS.md](./AGENTS.md): lineamientos permanentes.
