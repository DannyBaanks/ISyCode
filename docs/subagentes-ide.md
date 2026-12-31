# Subagentes en ISyCode IDE

Raíz `subagentes` (panel Avanzado → Subagentes):

- `lanzar(tarea, proveedor?, modelo?, modo?, pasos?, timeout_s?, presupuesto_tokens?, presupuesto_usd?)`
  pide aprobación cada vez (`approval_kind=subagent`, nunca modo auto).
  Sin proveedor/modelo usa los del padre; un padre en PLAN solo lanza hijos
  en PLAN. Presupuesto en USD solo si hay precio conocido (fail-closed).
- `listar`, `estado(id)`, `resultado(id)` de solo lectura, acotados a la
  conversación padre. `cancelar(id)` pide aprobación.
- El hijo corre con conversación propia, sin heredar grants de
  navegador/iPhone y sin raíz `subagentes` (profundidad 1). Sus acciones
  sensibles piden tarjeta por el canal del padre; lanzamiento manual desde
  el panel deniega toda aprobación del hijo.
- Límites: 3 concurrentes (cola FIFO), 8 vivos por conversación, pasos,
  timeout y presupuesto de tokens/USD cancelan al excederse.
- Recibos hash-chain en `.isycode-ide/subagent-receipts.jsonl`: tarea y
  resultado solo como hash+longitud, con proveedor/modelo, aprobación,
  límites, uso y estado final.
- Panel: selección de conexión/modelo con iconos, tarea, modo y límites;
  tarjetas en vivo con estado, tiempo, tokens, costo estimado o desconocido,
  último evento, cancelar y resultado/eventos expandibles.
