# 2026-12-01 16:47 · PostgreSQL · Cobro CoDi del demo

- **Qué cambió.** El Cobrar vinculado genera el QR de $0.01 para una cuenta PEY explícita. Los webhooks firmados y la conciliación liquidan el cobro una vez. La caja conserva el intento para retomar la consulta y muestra el importe recibido en el comprobante. Inventario registra los faltantes de ventas CoDi verificadas.
- **Por qué.** Preparar una demo nueva con PostgreSQL y mantener el historial de la demo anterior disponible para conciliación. La portada y sus formularios de interés también funcionan con el runtime PostgreSQL.
- **Evidencia.** Pruebas de PostgreSQL con PEY SIMULADO para reintentos, firma, monto, cuenta receptora, confirmación y movimientos. Render aplicó 001 y 003–011 en una base limpia. La prueba de alta y aislamiento bajo el rol restringido se revirtió y dejó cero comercios.
- **Riesgos abiertos.** Falta acordar el acceso del dueño sin SMS, configurar la cuenta receptora y obtener un respaldo verificado del SQLite activo. El flujo bancario real queda pendiente de aceptación humana.
