# 2026-12-02 22:45 · Fiado · Plazos, límites y exportación Gratis

- **Qué cambió.** El dueño edita el límite y el plazo habitual en el detalle de cada cliente. El cargo usa el plazo habitual o un vencimiento explícito en la fecha local del negocio. Los cambios de configuración aplican a cargos futuros.
- **Autorizaciones.** Android permite solicitar un cargo que supera el límite y lo mantiene pendiente sin afectar el saldo. El dueño puede autorizar una solicitud o registrar una excepción directa en la consola con un motivo. Se guardan el solicitante, el autorizador, el cargo y su motivo. Reintentos de aprobación devuelven el mismo cargo.
- **Exportación.** El CSV de movimientos está incluido en Gratis. Sólo el dueño del negocio puede descargarlo. Incluye identificadores, tipo, importe, medio, fecha, vencimiento y marca de autorización. Excluye nombres, contactos y texto libre.
- **Evidencia.** Dos negocios PostgreSQL 16 con rol restringido. Vencimiento por plazo y explícito, cambio de límite, aprobación en concurrencia, intento de acceso cruzado, liquidación y conciliación con CSV. Chromium confirmó la edición de condiciones, la aprobación con motivo y una descarga independiente para cada negocio.
- **Migración.** Actualización 021 → 022 y reaplicación comprobadas. Se conservaron los vencimientos, límites y borradores históricos.
- **Verificador.** 401 pruebas de servidor y 16 de app web aprobadas, 20 omitidas en la corrida general. 28 pruebas focalizadas de PostgreSQL y consola, más 13 de tenencia en PostgreSQL aislado.
- **Android.** Suite de 191 pruebas y ensamblado de release correctos con JDK 21. Corrida focalizada final de dos pruebas Compose, incluida la solicitud fuera de límite que conserva el saldo.
- **Alcance.** Datos simulados en QA local. Pendientes la publicación en Render y la validación en Samsung físico.
