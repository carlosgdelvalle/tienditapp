# 2026-12-03 00:57 · Tareas y Equipo

- **Rama** `cdv/tareas-y-equipo`, a partir de `71d7776`.
- El dueño puede fijar una fecha límite opcional y navegar entre pendientes, vencidas, completadas y archivadas. El vencimiento usa la fecha local del negocio. El historial de una tarea completada conserva el responsable, la hora, el título y la fecha límite.
- En **Mi turno → Mis tareas**, el empleado vinculado puede completar sus asignaciones cuando tiene conexión. Si se pierde la respuesta, puede repetir la acción sobre la misma tarea. PostgreSQL conserva la primera confirmación y revalida la membresía al escribir.
- **Equipo** muestra el estado de cada invitación y del celular, además del vencimiento de un reemplazo pendiente. Se reutilizó el reemplazo privado que invalida el acceso anterior al vincular el nuevo equipo.
- **Evidencia PostgreSQL.** Dos negocios SIMULADOS con rol restringido. La prueba cubrió aislamiento, fechas, asignaciones, revocación, reintentos simultáneos, un solo registro de finalización e invitaciones pendientes, aceptadas, revocadas y vencidas. El reemplazo conservó las tareas de la misma persona. La migración 025 se probó desde cero, sobre 024 y al reaplicarla. Las tareas previas conservaron su contenido, sin fecha ni marca de finalización.
- **Evidencia de interfaz.** Chromium en escritorio y 390 px al 200% con teclado. Se verificó el cambio de Vencidas a Completadas con atribución y el cambio de reemplazo pendiente a aceptado. La prueba de Compose al 200% pasó con fallo recuperable y reintento. La suite Android y el ensamblado de release pasaron.
- **Verificador.** 405 pruebas de servidor y 16 de app web aprobadas, 20 omitidas en la corrida general. 34 pruebas focalizadas con PostgreSQL.
- Pendientes la publicación en Render y la comprobación en un teléfono físico.
