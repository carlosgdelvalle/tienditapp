# 2026-12-03 05:30 · plataforma · rediseño de Salud y Comercios

- **Rama.** `cdv/redisenio-plataforma`. La revisión de diseño de Astra recomendó priorizar el recorrido de Operaciones desde la cola hasta el caso y de regreso.
- **Navegación.** Barra lateral en escritorio y menú plegable en móvil. Operación agrupa Salud, Comercios y Equipo. Las áreas simuladas llevan su propia agrupación. Las secciones disponibles se obtienen del rol de la sesión.
- **Salud.** Filtros y filas escaneables con gravedad y estado escritos. El expediente se abre junto a la cola en escritorio y ocupa la vista en móvil. Volver conserva filtros, página y foco cuando el registro sigue en la cola. El motivo de apertura, la visibilidad de una respuesta y las notas internas tienen tratamiento explícito.
- **Comercios.** Búsqueda y alta en la cabecera, seguimiento de CoDi y soporte visible en la lista, y administración por negocio en un bloque plegable. Se conservan capacidades, validaciones y rutas actuales.
- **QA.** Chromium con dos negocios aislados en PostgreSQL y cuentas de propietario de plataforma, Operaciones y Marketing. Se comprobó a 1280 px y a 390 px con zoom de 200 %, incluidos teclado, motivos auditados, privacidad de notas, retorno con filtros, navegación por permisos y el enlace desde Comercios. Verificador del proyecto en verde.
- **Publicación.** El cambio es local, sin migración. Pendiente revisión visual y autorización para publicar.
