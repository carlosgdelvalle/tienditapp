# 2026-12-02 · Folios y soporte compartido

- El historial busca por folio y enlaza cada venta a su detalle con los precios y cantidades registrados. El dueño puede abrir un ticket con o sin folio y consultar sus actualizaciones.
- Salud usa una cola operativa real con filtros y paginación. Operaciones puede asignar, comentar, actualizar, resolver y reabrir. El acceso al detalle registra su motivo. Las notas internas quedan fuera de la vista del negocio.
- Aplicar 016 antes de iniciar la nueva revisión. El esquema es aditivo y conserva los tickets abiertos y resueltos. La prueba PostgreSQL de dos negocios cubre folios ajenos, acceso auditado, notas internas, reintentos y reapertura.
