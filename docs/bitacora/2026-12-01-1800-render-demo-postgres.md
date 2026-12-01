# 2026-12-01 · Render · Inscripción privada y arranque PostgreSQL

- **Qué cambió.** Android inscribe un dispositivo con código privado de un solo uso. El código se almacena como digest y su consumo es atómico con la vinculación. En modo privado el alta pública y el SMS quedan deshabilitados.
- **Corte.** El proceso de arranque valida y archiva SQLite en el disco adjunto y conserva las credenciales internas en una base aparte. El nuevo runtime arranca con un rol de servicio restringido, un comercio demo y la clave CDV de PEY.
- **Evidencia.** La regresión verifica vencimiento, firma inválida, reuso, inicio de sesión con el dispositivo y alta de comercios cerrada.
