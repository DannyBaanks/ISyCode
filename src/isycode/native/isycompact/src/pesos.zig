//! Weights and cue words. Integers only. Where a number came from the corpus,
//! REGLAS.md says how; the rest are plain budget shares.
const compact = @import("compact.zig");

// Budget shares, in percent of the checkpoint.
pub const parte_pedidos = 35;
pub const parte_errores = 8;
pub const parte_tareas = 10;
pub const parte_pruebas = 7;
pub const parte_archivos = 16;

pub const pedido_ultimo = 2500;
pub const pedido_reciente = 420;
pub const pedido_minimo = 90;

pub const frase = 6;
pub const frase_resultado = 14;
pub const frase_pendiente = 16;
pub const frase_decision = 14;
pub const frase_cierre = 14;
pub const frase_previo = 10;
pub const frase_max = 300;
pub const comando = 4;
pub const comando_max = 170;
pub const salida = 10;
pub const salida_por_resultado = 3;
pub const recencia_piso = 40;
pub const costo_linea = 12;
pub const ganancia_minima = 4;

/// What an identifier is worth: how likely the agent needs it afterwards.
pub fn ident(x: compact.Ident, total: u32) u32 {
    var w: u32 = switch (x.kind) {
        .ruta => 10,
        .url => 6,
        .hash => 4,
        .simbolo => 5,
        .numero => 2,
    };
    if (x.in_args) w += 8;
    if (x.in_user) w += 8;
    if (x.in_agent) w += 6;
    if (x.edits > 0) w += 8;
    // 1, 2, 4, 8… mentions.
    w += 3 * @min(6, 31 - @clz(@max(1, x.count)));
    return w * (30 + 70 * (x.last + 1) / total) / 100;
}

pub const cue_resultado = [_][]const u8{
    "\\b(fall(a|an|ó|aron|os?|ido)|bugs?|errore?s?|fail(s|ed|ing|ure)?|broken|crash)\\b",
    "\\b(pas(a|an|ó|aron)|pass(es|ed|ing)?|verdes?|green|prueb(a|as)|tests?)\\b",
    "\\b(termin(ó|ado|ada|aron)|qued(ó|aron|a listo)|list(o|a|os)|complet(o|a|ado|ed)|done|finished|ready)\\b",
    "\\b(arregl(o|é|ado|ada)|corregid[oa]|fix(ed|es)?|resuelt[oa]|solved|instalad[oa]|installed|guardad[oa]|subid[oa]|pushed)\\b",
    "\\b(commits?|merge[ds]?|mergead[oa]|pull request|PR #?[0-9]+|release|versión)\\b",
};

pub const cue_pendiente = [_][]const u8{
    "\\b(falta(n|ba|rá)?|pendientes?|por hacer|sin (probar|verificar|commit|subir|resolver)|aún no|todavía no|todavía|sigue(n)? sin)\\b",
    "\\b(pending|todo:|remaining|not yet|still (need|needs|missing|failing|open)|next step|siguiente paso|bloquead[oa]|blocked|espera(ndo)? (a|tu|que|respuesta))\\b",
};

pub const cue_decision = [_][]const u8{
    "\\b(decid(í|imos|ió|ido)|decisión|eleg(í|imos|ido)|elig(ió|iendo)|en vez de|en lugar de|porque|la causa|causa raíz|regla|nunca|siempre|no (usar|tocar|borrar|hagas))\\b",
    "\\b(decided|decision|chose|instead of|because|root cause|must not|never|always|trade-?off|convención|acordamos|quedamos en)\\b",
};

pub const cue_narra = [_][]const u8{
    "^(ahora |primero |luego |después |mientras |además |ok,? |bien,? |listo,? )?(voy|vamos|reviso|miro|corro|hago|busco|leo|veo|déjame|abro|compruebo|verifico|empiezo|sigo|lanzo|pruebo)\\b",
    "^(now |first |then |next |ok,? )?(let me|i'll|i will|i'm going|let's|checking|looking|reading|running)\\b",
};

pub const cue_fallo = [_][]const u8{
    "[a-z]+(error|exception)\\b",
    "\\b(error|errores|exception|traceback|fail(ed|ure)?|fatal|panic|denied|not found|no such|cannot|can't|undefined|expected|assert|falló|no se puede|no existe|denegado|timeout|timed out)\\b",
};

pub const cue_salida = [_][]const u8{
    "^\\[[^ \\]]+( \\([^)]*\\))? [0-9a-f]{7,12}\\] ",
    "\\b[0-9]+ (passed|failed|tests? (passed|failed)|pruebas? pas)",
    "https://github\\.com/[^ ]+/pull/[0-9]+",
};

/// Commands whose verdict matters more than their text.
pub const cue_prueba = [_][]const u8{
    "^((sudo|nice|time|timeout|env|rtk|[A-Z_]+=[^ ]*|-[^ ]*|[0-9]+s?) +)*([^ ]*/)?(pytest|make|tsc|ruff|mypy|ctest|xcodebuild|zig (build|test)|cargo (test|build|check|clippy)|go (test|build|vet)|swift (build|test)|(npm|pnpm|yarn|bun)( run)? [^ ]*(test|build|check|lint)|gh pr|git (push|merge|rebase))\\b",
    "^((sudo|nice|time|timeout|env|rtk|[A-Z_]+=[^ ]*|-[^ ]*|[0-9]+s?) +)*(python3?|bash|sh|node|bun) +(-m +)?[^ ]*(pytest|unittest|test|verify|check|build|gate|smoke)",
};
