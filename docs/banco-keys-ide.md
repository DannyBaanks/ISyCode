# Banco de keys en Proveedores

Cada conexión API admite hasta 3 keys (Key 1/2/3), guardadas enmascaradas en
el keyring del sistema (slot 1 histórico, slots 2/3 como entradas separadas).
Ningún valor de key se escribe en config, logs ni llega al modelo: en disco
solo vive el estado del banco (`key_chain`, `key_active`, `key_exhausted`).

Con **[->] Encadenar keys** activo, si la key activa falla por rechazada
(401), sin permiso (403), límite de uso/tokens por minuto (429) o cuota/saldo,
la IDE marca ese slot agotado, encadena la siguiente key y reintenta la misma
petición en silencio. El error solo se manda cuando se acaban todas las keys
del banco. Ante un límite por minuto también rota si ya llegó razonamiento.
La IDE omite el prefijo repetido de hasta 32 000 caracteres y, si la respuesta
ya tenía texto, pide continuar desde ese punto. Al agotarse la última clave
el banco queda bloqueado hasta reactivarlo o guardar una clave nueva.

**Reactivar todas** vuelve a marcar el banco disponible con Key 1 activa
(tras recargar saldo o esperar a que pase el límite por minuto). Guardar una
key nueva en un slot también lo reactiva.
