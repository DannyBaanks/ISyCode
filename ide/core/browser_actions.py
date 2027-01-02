"""Acciones del navegador embebido sobre la misma vista que mira la persona.

Por qué no Playwright: QtWebEngine es Chromium, pero su conexión de depuración no acepta a
Playwright ("Browser context management is not supported"), y el puerto que pide se abre al
arrancar el motor y queda abierto toda la sesión: cualquier programa de la computadora podría
manejar las pestañas sin tarjetas y sin respetar Tomar control. Aquí el ratón y el teclado entran
como eventos de Qt a la vista (la página los recibe como de una persona) y este módulo pone lo
que Playwright hace alrededor: buscar el elemento, traerlo a la vista, comprobar que nada lo tapa
y decir en qué punto tocar. Sin Qt: el panel (ui/panels/navegador.py) mueve el puntero.
"""
from __future__ import annotations

import json

#: Busca también dentro de los componentes con shadow DOM abierto.
DEEP_JS = r"""
  const deepAll = (selector, root, out) => {
    out = out || [];
    for (const el of (root || document).querySelectorAll('*')) {
      if (el.matches(selector)) out.push(el);
      if (el.shadowRoot) deepAll(selector, el.shadowRoot, out);
    }
    return out;
  };
  const byRef = ref => window.__isyRef ? window.__isyRef(ref) : deepAll('[data-isy-ref="' + ref + '"]')[0] || null;
"""

_POINT_JS = r"""
  const clean = s => String(s || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  const owns = (el, hit) => {
    for (let node = hit; node; node = node.parentNode || node.host) if (node === el) return true;
    const label = hit && hit.closest ? hit.closest('label') : null;
    return !!label && label.control === el;
  };
  const pointOf = el => {
    const r = el.getBoundingClientRect();
    if (!(r.width > 0 && r.height > 0)) return {error: 'hidden'};
    const root = el.getRootNode();
    const look = root.elementFromPoint ? root : document;
    let cover = null;
    for (const [fx, fy] of [[.5,.5],[.25,.5],[.75,.5],[.5,.25],[.5,.75],[.1,.5],[.9,.5]]) {
      const x = r.left + r.width * fx, y = r.top + r.height * fy;
      if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) continue;
      const hit = look.elementFromPoint(x, y);
      if (owns(el, hit)) return {x, y, w: r.width, h: r.height};
      cover = cover || hit;
    }
    if (!cover) return {error: 'offscreen'};
    return {error: 'covered', by: cover.tagName.toLowerCase() + ' ' + clean(cover.getAttribute('aria-label') || cover.innerText)};
  };
"""


def _js(body: str, **data) -> str:
    return "(() => { const p = " + json.dumps(data) + ";" + DEEP_JS + _POINT_JS + body + " })()"


def locate_js(ref: str, *, scroll: bool = True) -> str:
    """Trae el elemento a la vista y devuelve el punto donde tocarlo, o por qué no se puede."""
    return _js(r"""
      const el = byRef(p.ref);
      if (!el) return JSON.stringify({ok: false, error: 'ref_not_found'});
      if (p.scroll) el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
      const at = pointOf(el);
      const drag = el.closest('[draggable="true"],a[href],img');
      return JSON.stringify({ok: !at.error, ...at, draggable: !!drag, tag: el.tagName.toLowerCase(),
                             type: (el.type || '').toLowerCase()});""", ref=ref, scroll=scroll)


def focus_js(ref: str) -> str:
    """Antes de teclear: el foco está en ese campo (nunca una contraseña) y su texto, seleccionado."""
    return _js(r"""
      const el = byRef(p.ref);
      if (!el) return JSON.stringify({ok: false, error: 'ref_not_found'});
      if ((el.type || '').toLowerCase() === 'password') return JSON.stringify({ok: false, error: 'password'});
      const active = () => el.getRootNode().activeElement === el || el.contains(document.activeElement);
      if (!active()) el.focus();
      if (!active()) return JSON.stringify({ok: false, error: 'not_editable'});
      if (el.readOnly || el.disabled) return JSON.stringify({ok: false, error: 'not_editable'});
      if (el.select) { try { el.select(); } catch (e) {} }
      else if (el.isContentEditable) getSelection().selectAllChildren(el);
      return JSON.stringify({ok: true, multiline: el.tagName === 'TEXTAREA' || el.isContentEditable});""", ref=ref)


def value_js(ref: str) -> str:
    return _js(r"""
      const el = byRef(p.ref);
      if (!el) return JSON.stringify({ok: true, gone: true});
      return JSON.stringify({ok: true, value: 'value' in el ? el.value : el.innerText});""", ref=ref)


def select_js(ref: str, option: str) -> str:
    """Lista desplegable: por texto visible o por valor, con los eventos que espera la página."""
    return _js(r"""
      const el = byRef(p.ref);
      if (!el) return JSON.stringify({ok: false, error: 'ref_not_found'});
      if (el.tagName !== 'SELECT') return JSON.stringify({ok: false, error: 'not_select'});
      const same = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const all = [...el.options], want = same(p.option);
      const found = all.find(o => same(o.label || o.text) === want) || all.find(o => same(o.value) === want);
      if (!found || found.disabled)
        return JSON.stringify({ok: false, error: 'no_option', options: all.slice(0, 40).map(o => clean(o.label || o.text))});
      el.focus(); el.value = found.value; found.selected = true;
      el.dispatchEvent(new Event('input', {bubbles: true})); el.dispatchEvent(new Event('change', {bubbles: true}));
      return JSON.stringify({ok: true, chosen: clean(found.label || found.text)});""", ref=ref, option=option)


def html_drag_js(ref: str, target: str) -> str:
    """Arrastre HTML5: con el ratón abriría un arrastre del sistema, que se queda esperando una mano."""
    return _js(r"""
      const a = byRef(p.ref), b = byRef(p.target);
      if (!a || !b) return JSON.stringify({ok: false, error: 'ref_not_found'});
      const source = a.closest('[draggable="true"],a[href],img') || a, data = new DataTransfer();
      const send = (el, type) => {
        const r = el.getBoundingClientRect();
        return el.dispatchEvent(new DragEvent(type, {bubbles: true, cancelable: true, composed: true, dataTransfer: data,
          clientX: r.left + r.width / 2, clientY: r.top + r.height / 2}));
      };
      send(source, 'dragstart'); send(b, 'dragenter');
      const taken = !send(b, 'dragover');
      if (taken) send(b, 'drop');
      send(source, 'dragend');
      return JSON.stringify({ok: true, taken});""", ref=ref, target=target)


# Dónde está cada iframe hijo en el viewport de ESTE marco: el host suma el
# origen de contenido (rect + borde + padding) al punto que devuelve el JS
# del marco hijo y el ratón de Qt cae dentro del iframe, cross-origin o no.
# Se listan todos (también ocultos) para que el orden case con children().
FRAME_RECTS_JS = r"""
(() => {
  const out = [];
  for (const el of document.querySelectorAll('iframe,frame')) {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    const px = v => parseFloat(v) || 0;
    out.push({src: el.src || '', name: el.name || '', id: el.id || '',
      x: r.left + px(st.borderLeftWidth) + px(st.paddingLeft),
      y: r.top + px(st.borderTopWidth) + px(st.paddingTop),
      w: r.width, h: r.height,
      visible: r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none'});
  }
  return JSON.stringify({ok: true, frames: out});
})()
"""


SCROLL_STATE_JS = ("(() => { const d = document.scrollingElement || document.documentElement;"
                   " return JSON.stringify({ok: true, y: Math.round(d.scrollTop),"
                   " max: Math.max(0, Math.round(d.scrollHeight - d.clientHeight)), h: d.clientHeight}); })()")


def jump_js(end: bool) -> str:
    return ("(() => { const d = document.scrollingElement || document.documentElement; d.scrollTo({top: "
            + ("d.scrollHeight" if end else "0") + ", behavior: 'instant'}); return " + SCROLL_STATE_JS.removesuffix("()") + "(); })()")


ACTIVE_JS = ("(() => { let a = document.activeElement; while (a && a.shadowRoot && a.shadowRoot.activeElement)"
             " a = a.shadowRoot.activeElement;"
             " return JSON.stringify({ok: true, password: !!a && (a.type || '').toLowerCase() === 'password'}); })()")


def wait_js(text: str) -> str:
    return ("(() => JSON.stringify({ok: true, found: String(document.body ? document.body.innerText : '')"
            ".replace(/\\s+/g, ' ').toLowerCase().includes(" + json.dumps(" ".join(text.split()).lower()) + ")}))()")


# Teclas con nombre. Las letras van con escribir; copiar, cortar y pegar no se ofrecen porque
# el portapapeles es de la persona.
KEYS = {
    "enter": "Key_Return", "intro": "Key_Return", "tab": "Key_Tab", "escape": "Key_Escape", "esc": "Key_Escape",
    "espacio": "Key_Space", "space": "Key_Space", "borrar": "Key_Backspace", "backspace": "Key_Backspace",
    "suprimir": "Key_Delete", "delete": "Key_Delete", "arriba": "Key_Up", "arrowup": "Key_Up",
    "abajo": "Key_Down", "arrowdown": "Key_Down", "izquierda": "Key_Left", "arrowleft": "Key_Left",
    "derecha": "Key_Right", "arrowright": "Key_Right", "inicio": "Key_Home", "home": "Key_Home",
    "fin": "Key_End", "end": "Key_End", "repag": "Key_PageUp", "pageup": "Key_PageUp",
    "avpag": "Key_PageDown", "pagedown": "Key_PageDown", "a": "Key_A", "z": "Key_Z",
}
MODIFIERS = {"ctrl": "ControlModifier", "control": "ControlModifier", "shift": "ShiftModifier",
             "mayus": "ShiftModifier", "alt": "AltModifier"}
MAX_KEYS = 20


def parse_keys(value) -> list[tuple[str, tuple[str, ...]]] | None:
    """«Tab Tab Enter» o «Ctrl+A» -> [(tecla de Qt, modificadores)], o None si algo no se permite."""
    words = str(value or "").replace(",", " ").split()
    if not words or len(words) > MAX_KEYS:
        return None
    parsed = []
    for word in words:
        *mods, name = word.lower().split("+")
        if name not in KEYS or any(m not in MODIFIERS for m in mods):
            return None
        if name in {"a", "z"} and [MODIFIERS[m] for m in mods] != ["ControlModifier"]:
            return None
        parsed.append((KEYS[name], tuple(MODIFIERS[m] for m in mods)))
    return parsed


#: Lo que el panel contesta cuando una acción no se pudo hacer -> (código, explicación para el modelo).
ERRORS = {
    "password": ("BROWSER_PASSWORD_DENIED", "El agente no escribe contraseñas; pide Tomar control."),
    "covered": ("BROWSER_COVERED", "Otro elemento lo tapa"),
    "hidden": ("BROWSER_NOT_VISIBLE", "El elemento ya no se ve; lee de nuevo."),
    "offscreen": ("BROWSER_NOT_VISIBLE", "El elemento quedó fuera de la vista; desplaza la página y lee de nuevo."),
    "not_editable": ("BROWSER_NOT_EDITABLE", "Ese elemento no acepta texto."),
    "not_select": ("BROWSER_NOT_SELECT", "Ese elemento no es una lista desplegable; usa click."),
    "no_option": ("BROWSER_NO_OPTION", "Esa opción no está en la lista"),
    "frame_gone": ("BROWSER_REF_STALE", "Ese iframe ya no está o navegó; lee de nuevo."),
    "frame_offset": ("BROWSER_FRAME_OFFSET", "No se pudo ubicar el iframe en la página para tocar dentro; lee de nuevo."),
    "panel_hidden": ("BROWSER_PANEL_HIDDEN", "El panel del navegador está cerrado y esta acción necesita la página a la vista; "
                                             "pídele a la persona que lo abra."),
}


def explain(data: dict) -> tuple[str, str]:
    code, message = ERRORS.get(str(data.get("error") or ""), ("BROWSER_REF_STALE", "El elemento ya no está; lee de nuevo."))
    if data.get("error") == "covered":
        message += f": {data.get('by') or 'desconocido'}. Ciérralo o desplaza la página, y lee de nuevo."
    elif data.get("error") == "no_option":
        message += ". Opciones: " + "; ".join(str(o) for o in data.get("options") or [])
    return code, message
