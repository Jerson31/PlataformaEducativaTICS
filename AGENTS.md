# TeamProof AI

TeamProof AI organiza trabajos grupales universitarios y hace visibles las contribuciones. Es un proyecto académico funcional con un plazo inicial de 12 horas: prioriza soluciones simples, mantenibles y visualmente cuidadas.

## Arquitectura y alcance

- Usa Python 3.12, FastAPI y Uvicorn, con plantillas Jinja2 y HTML, CSS, JavaScript y Bootstrap 5. Usa SQLite con SQLAlchemy 2 y Pydantic para configuración y validación.
- Mantén separadas las rutas, la configuración, la persistencia, la lógica de negocio y la interfaz. Calcula estadísticas y reglas de negocio en el servidor, no en las plantillas ni en el navegador.
- Implementa solo lo autorizado en cada fase. No modifiques comportamiento previamente validado sin una razón concreta ni añadas dependencias para funcionalidades que aún no existen.
- El alcance futuro incluye proyectos y equipos; roles de docente, coordinador y estudiante; análisis de indicaciones y competencias; asignación por habilidades, disponibilidad y carga; Kanban; evidencias en imagen, PDF y texto; revisión humana asistida por IA; recordatorios y bloqueos por Telegram; y reportes PDF de contribuciones.
- Trata las carreras como datos o configuración extensible. Ingeniería de Sistemas y Administración de Empresas son las iniciales; añadir otra no debe exigir cambios en la lógica principal.
- Comparte modelos, formularios y flujos entre modalidades. Un proyecto académico lo crea y supervisa un docente; uno autónomo lo crea un estudiante, sin docente registrado, con un equipo y coordinación inicial automáticos.
- Ambas modalidades comparten planificación, asignación, tablero, evidencias y Telegram. Los reportes quedan para una próxima fase.
- Incorpora OpenAI Responses API, PyMuPDF, python-telegram-bot, APScheduler, ReportLab y Chart.js cuando sus módulos lo requieran. Reserva Docker, Docker Compose y GitHub Actions para las fases correspondientes. No uses React, Node.js, Kubernetes ni microservicios complejos.

## Interfaz

- Escribe la interfaz y los mensajes dirigidos a usuarios en español. Usa navegación lateral limpia, Inter con alternativas locales, iconos Lucide o SVG consistentes y diseños responsivos y accesibles.
- Mantén la paleta de marca: principal `#294A65`, texto `#243548`, fondo `#F6F7F9`, superficies `#FFFFFF` y éxito `#48775B`. Usa bordes sutiles, jerarquía visual clara y espaciado equilibrado.
- Evita emojis, adornos sin propósito, degradados excesivos, animaciones innecesarias, textos comerciales genéricos y estética futurista. No muestres controles inoperantes ni indicadores ficticios como resultados reales. Identifica explícitamente los datos de demostración.

## Seguridad e IA

- Configura secretos mediante variables de entorno y archivos locales `.env`; documenta las variables en `.env.example` sin credenciales reales. No versiones secretos, entornos virtuales, bases de datos locales ni evidencias.
- Aplica permisos por rol en el servidor. Cuando se incorporen cargas, valida el tipo, tamaño y acceso a los archivos y mantenlos fuera del directorio de estáticos públicos.
- La coordinación pertenece a una membresía de equipo, no al usuario global. En proyectos académicos, mantén separados el padrón que habilita el docente y la pertenencia efectiva a un equipo. En los autónomos, el coordinador puede incorporar estudiantes registrados por su correo sin exponer un directorio global.
- Inicializa SQLite sin eliminar ni reemplazar datos. La demostración es optativa y no se carga desde el arranque de FastAPI.
- No inventes resultados de APIs externas. La IA no certifica autoría, no determina plagio ni asigna calificaciones. La revisión humana conserva la decisión sobre las evidencias.
- Trata PDF e indicaciones como datos no confiables. Usa Structured Outputs y verifica el grafo, las fechas y las competencias antes de guardar. No uses OpenAI para calcular responsables.
- Mantén el catálogo de competencias compartido por proyecto y los borradores, actividades definitivas y asignaciones aislados por equipo. Aprobar o regenerar un borrador no debe sobrescribir actividades ya aprobadas.
- Confirma competencias sin cerrar el borrador y exige responsables viables para aprobar. Recupera las asignaciones de planes aprobados sobre las actividades originales, sin duplicar tareas ni contabilizar dos veces la carga. Las reasignaciones en progreso requieren justificación y auditoría; no se alteran las actividades en revisión o completadas.
- Trata los niveles de competencia como recomendaciones, incluso los marcados para sugerir apoyo en datos anteriores. Distingue «nivel 0 declarado» de «sin declarar». Maximiza las actividades asignables dentro de plazos y capacidad, procura la participación del equipo y conserva los pesos 40/25/25/10. Reconsidera el primer reparto antes de descartar tareas; una predecesora sin responsable no impide recomendar a alguien para su sucesora, pero conserva su impacto en los plazos y debe completarse antes de iniciar la sucesora. Nunca cambies perfiles para acomodar una asignación.
- Solo una decisión humana de un revisor autorizado y distinto del responsable y del autor completa una actividad. Conserva las versiones y la trazabilidad; los enlaces HTTPS se revisan manualmente y nunca se descargan desde el servidor.
- Ejecuta Telegram en un proceso separado; usa endpoints internos autenticados y revalida permisos en los servicios web. Conserva hashes de vinculación de un solo uso y deduplicación persistente; no registres tokens, credenciales ni contenido de chats.

## Validación

- Usa nombres descriptivos y consistentes. Añade o actualiza pruebas de Pytest para cambios de comportamiento y verifica las rutas por sus entradas normales.
- Ejecuta `python -m pytest` desde la raíz con el entorno virtual del proyecto y comunica los resultados reales y cualquier limitación de verificación.
