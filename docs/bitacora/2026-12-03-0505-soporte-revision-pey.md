# 2026-12-03 05:05 · consola · Soporte y revisión con PEY

- **Rama.** `cdv/soporte-y-revision-pey`.
- **Soporte.** El dueño abre, responde, resuelve y reabre tickets con folio opcional. Salud concentra los casos de Operaciones por negocio, gravedad, responsable y estado. La consulta del caso registra un motivo. El historial interno queda restringido a Operaciones y Administración. La migración 027 agrega historial, versiones y claves de idempotencia.
- **CoDi.** Dueño, Operaciones y Android comparten la reserva de consulta. La revisión usa la configuración del cobro original. Los eventos registran el resultado sin datos de cuenta ni respuestas de PEY. La confirmación conserva la ruta de aplicación verificada y mantiene abierto el ticket.
- **QA.** PostgreSQL aislado con dos negocios SIMULADOS y rol restringido. Se probó 027 desde cero, sobre 026 y reaplicada. Se comprobó la privacidad del historial, el reintento y la edición concurrente, el tiempo de espera de PEY, la rotación de configuración, la discrepancia de importe y el cruce con un webhook. El cobro verificado afectó existencias una sola vez.
- **Pruebas.** Verificador del proyecto en verde (407 pruebas de servidor aprobadas, 20 omitidas y 16 de la app aprobadas). Suite con PostgreSQL: 49 aprobadas. Android: seis pruebas de flujo con Robolectric y compilación de release aprobadas.
- **Interfaz.** Chromium en escritorio y a 390 px con zoom al 200 %. Se comprobaron apertura y reapertura, navegación por teclado, respuestas visibles, filtrado de negocios, consulta de PEY sin configuración y cambio de negocio durante una solicitud de ticket.
- **Publicación.** Pendiente de autorización de Carlos. Aplicar 027 antes de publicar la revisión probada. Para revertir aplicación, conservar la migración y el historial.
