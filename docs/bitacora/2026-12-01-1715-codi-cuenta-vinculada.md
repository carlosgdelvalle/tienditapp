# 2026-12-01 · CoDi PostgreSQL · Cuenta vinculada a CDV

- **Qué cambió.** El cobro usa la cuenta vinculada en PEY a la clave configurada para el comercio de demostración. La confirmación por webhook acepta la ausencia del identificador bancario para los QR nuevos y valida la firma, el QR guardado y el importe. Los QR históricos con cuenta explícita conservan su validación. La consulta de PEY exige estado pagado.
- **Por qué.** PEY aceptó el QR de un centavo con la cuenta vinculada a la clave CDV y rechazó el identificador de BAZ enviado explícitamente.
- **Evidencia.** La regresión comprueba que no se envía el identificador, confirma por consulta y webhook, descarta pendientes y comprueba el registro de pagos y movimientos en PostgreSQL.
- **Alcance.** Un comercio de demostración por clave. El corte de Render y el acceso público siguen sujetos al plan de despliegue.
