# Accepted ISyCode visual standard — v1

Accepted by Danny on 2026-10-11. Scope: the Python/Textual ISyCode TUI in this repository. This standard is not the Qt ISyCode-IDE standard and does not grant authority to runtime tools.

## Visual direction

- **Contraste esencial**, proposal 1: flat black surfaces, white main text, muted secondary text, cyan focus/selection, thin consistent frames and separators.
- Preserve the landscape, cat and chat identity when changing menu chrome.
- Group Settings into Conversation, Preferences, Permissions and Connections. Do not repeat category names at the beginning of every setting row.
- Keep Overview/Files sidebar sections flat. Use progressive detail and reserve space for status text rather than nesting framed containers.
- Use one search/list/detail pattern, one field/help/error pattern and one decision/diff pattern across menu families. A new menu should fit a pattern before it adds a new surface style.
- Regular body weight; emphasis for titles, selection and explicit actions. Do not make an entire list bold.
- Symbols identify functions; text identifies state. Neutral availability is not a green success result. State must remain understandable in ASCII and without color.

The palette and profile are in [tokens.json](../assets/tokens.json). Common scoped TCSS is in [tokens.tcss](../assets/tokens.tcss). These are reusable authoring assets; they have not been wired into production.

## Translation glossary

Added 2026-10-23 at Danny's request. Spanish and Chinese translate the explanation, not developer jargon a programmer already reads in English. Keep these in English in every locale: commit, push, merge, diff, branch, stream, steer, snapshot, lane, batch, token, prompt, endpoint, hook, lease, owner, API key, sandbox, and product or protocol names (Workspace Authority, IsySentinel, Gateway, MCP, LSP, Bridge, Classic, Flow, Security). Spanish uses "workspace" (not "espacio de trabajo"); "Espacio" names only the Space key. Chinese keeps 工作区 for workspace, its standard term. Every message passed to `tr()` needs an en/es/zh catalog entry (`test_every_literal_ui_message_has_a_catalog_entry`).

## Role colors

Added 2026-10-23 at Danny's request (opencode-style agent switch). Each ISyCode role has one identifying color in `role_colors` of [tokens.json](../assets/tokens.json); `catalog.py` is the runtime source. With a role selected, the composer frame takes that color and names the role in its title (`● coder`, `* coder` in ASCII mode), and each answer gets a thin left rule in the color of the role it was asked under, with the role name after its time. The name always accompanies the color, so the role reads without color. No role keeps the neutral/cyan frame. Shift+Tab anywhere in the main chat (not in dialogs or the command menu) walks Build, Plan and the ISyCo motors, then back to no role; specialists stay in the Role menu. A role color is identity, not a state: it never means success, warning or a grant. GUS, the ISyCode maintainer (ADR 0011), uses the `maintainer` role color for its window title and its lines; its own transcript never enters the chat.

## Workspace chrome

Added 2026-10-23 at Danny's request. There is no header row above the chat: the landscape starts at the top. The `:3_ ISYCODE` wordmark and the launch folder head the workspace rail, keeping the path's end when it is clipped (full path in the tooltip and the identity dialog). The workspace mode is a chip in the bottom bar just left of ⚙ (`◇ Classic`, `[C] Classic` in ASCII mode; cyan for Classic, muted otherwise). Clicking it opens the mode dialog with Classic, Flow and Security, the current one marked; Esc or Cancel keeps the mode, and a choice goes through the same confirmed switch as Settings → Authority → Workflow (pending approvals and session permissions are invalidated). The bar is measured: when it cannot fit every button, the model yields first (the idea box title names it), then the mode chip (the rail identity line names the mode).

## Landscape and activity cat

Changed 2026-11-12 at the user's request ("render it well where it can, remove it where it cannot; make the pixels smaller"). The startup landscape is drawn with quadrant cells: four quarters and two colours per cell, twice the horizontal detail of the earlier half blocks. Its source is averaged as light, so lanterns, windows and stars survive reduction. The picture is fitted to the chat it has, never to the terminal height alone: a wide chat shows the whole panorama; below about 98 columns it crops toward the lighthouse and the moon at a fixed scale instead of shrinking into noise; a shallow chat gets a narrower centred strip that still holds the moon and the lantern; under 52 columns or 8 rows, or with ASCII-only display on, there is no picture — only the two-line `ISYCODE · model · mode` status. The board counts the startup notices beneath it, so the idle screen never needs a scrollbar, and a board already scrolled into history refits its width when the window changes.

The activity cat keeps its outline Braille drawing. While a turn runs it paces its track one dot per tick, steps every other tick, sways its tail, and stops, blinks and turns round at each end. At rest the curled cat sits beside the caption when the column has room (20 cells for `Chat ready`); a narrower column shows a whole cat lying above the caption rather than a clipped piece beside it, and under 10 cells the caption stands alone. ASCII-only display replaces both drawings with `=^.^=` and `=-.-= z`. Reduced motion still stops the walk.

## Sessions board states

Added 2026-11-27 at Danny's request (agy-dash/claude-dash style). The Sessions board groups conversations by state: `● Working` (the turn on screen), `◐ Background` (a turn running in a lane that is not on screen), `◆ Needs input` and `○ Idle`; ASCII mode uses `*`, `~`, `?`, `-`. The section titles and the detail panel name the state, so it reads without color. Each row shows model, title, an estimated context badge (`~34%` of the model window when the window is known, `~12k` tokens otherwise; green under 60 %, yellow under 85 %, red above) and age; a muted `you:`/`ai:` last-message line appears only when the list has at least 8 rows, so 80×24 keeps one line per conversation. The context badge is a local ~4 chars/token estimate of the saved transcript, never a provider measurement.

## Agent Markdown tables and drawn boxes

Added 2026-11-27 at Danny's request. Markdown tables in agent replies render as box-drawing grids (`┌─┬─┐`, ASCII `+-|` in ASCII mode) with muted borders, a bold header row and the column alignment from the delimiter row. Column widths are measured in terminal cells (CJK and emoji count 2) and fit the chat content width: narrow columns keep their width, wide ones share the rest and wrap on words inside the column, never through a border. Below about six cells per column the table becomes `header: value` records. `---` rules span the content width. Boxes the model draws in prose (box-drawing runs or `+---+`) are shown verbatim as text blocks; pipe tables stay tables. Whole-box copy still returns the original Markdown. Verified at 80×24 and 120×40 with Textual screenshots, including a resize; not yet checked in a real terminal font.

## Typography and compatibility

The accepted comparator profile is **Ubuntu Sans Mono / Unicode / 14 CSS px / 1.3 line-height**. Textual does not set a terminal's font family or point size. Preserve the user's terminal settings unless their request specifically changes them. Calibrate terminal cell metrics separately; 14 CSS px is not a tested GNOME Terminal point size.

The comparator uses DejaVu Sans Mono for symbols absent from Ubuntu, with browser-only scaling. Its font data was checked; terminal fallback and widths are still unverified. Reserve a stable symbol column using measured cell width, retain an ASCII mode, and avoid requiring Nerd Fonts for the selected Unicode mode. Do not treat browser SVG rendering as terminal support.

## Behavior targets

Turn history (2026-12-14). Only tool calls and their details fold under one activity row at the first call of each turn. Click or Space on that row shows the chronological list. Click or Space on an individual title reveals its own detail immediately below it. Keep command output and diffs with their call. Keep all assistant messages (including interim updates), timestamps, user messages and explicit block notices visible. Thought previews remain visible and expand independently. A focus change must preserve row height. Clicking a title is distinct from selecting or copying the text inside it.

Content-box expansion uses **Space only** on a focused, non-editable content box. Exception approved by Danny on 2026-12-03 for Sello ISyCo tool cards: Enter toggles expanded/collapsed, Space retains the structured/raw/collapsed cycle, and c explicitly copies the retained raw output through ClipboardOwner. These non-priority shortcuts apply only when the card or its read-only body has focus; editable fields, real controls and generic cards keep their keys. Space in an editable field inserts a space. Double-click opens the copy menu without expanding or copying immediately. Selection copy uses only the mouse-selected characters; whole-box copy is an explicit separate option. Enter continues to activate real controls and menu choices.

Workspace Authority, IsySentinel, execution owners and the journal retain their contracts. A new icon, animated check or selected row must not imply a grant or successful action. Permissions UX follows the repository's existing Classic/Security roadmap gates.

## Adaptive box and modal sizing (Anti-Void & Anti-Slit)

Question dialogs (2026-12-14). Give each answer four open corners (┌ ┐ └ ┘), a stable number and a left-aligned label. Wrap the full label beneath its first character. Use the cyan focus surface and a pointer so the keyboard selection also reads in monochrome. Arrow keys move between answers, Tab reaches the other controls, Enter or a click submits and Esc cancels. Keep actions outside the scrolling content. Size short dialogs to their contents and give long previews a bounded scroll area that grows with the terminal.

Let the user read the chat before answering. Minimize or F3 hides the question and removes the dimming. Keep a one-line return button at the bottom. The wheel, arrows and page keys scroll the transcript. The return button, F3 or Esc restores the pending question with the same choice or draft. Only an explicit answer or cancellation resolves it.

Added 2026-10-25 at Danny's request. Dialogs, cards, modal windows and expandable content boxes must dynamically adapt to their text length, respecting proportional limits:

- **Anti-Void (No a la ventana gigante para 2 líneas):** No modal screen, approval prompt, confirmation card or simple action menu should set fixed `height: 90%` or `height: 94%`. Small contents (confirmations, rename, single-note views, short question prompts) must use `height: auto` with a sensible minimum (e.g., `min-height: 8-12` rows) and bounded `max-height: 88-90%`, scrolling internally (`overflow-y: auto`) only when text exceeds the bound.
- **Anti-Slit (No a la tira aplastada de 1 línea):** Boxes must not collapse into a single-line horizontal slit when containing brief notes or title bars. They declare a balanced `min-height` (at least 3 visible lines in composer boxes like `#idea-box` and `#shell-box`, at least 8-10 rows in dialogs with title, copy, and buttons) and proportional `min-width: 44-52` cells so the frame feels like a balanced card rather than a ribbon.
- **Content-adaptive expansion:** Expandable output cards (such as `CommandOutputCard`) when expanded must not force a flat 18-row void when the command produced 1 line ("ok"); they use `height: auto; min-height: 6; max-height: 18;` fitting the actual output.
- **Proportional modal width tiers:**
  - Narrow/Confirmation: `min-width: 40; width: 64-68; max-width: 90%;`
  - Standard Dialog: `min-width: 48; width: 80-84; max-width: 94%;`
  - Wide/Form/Diff: `min-width: 60; width: 92-100; max-width: 96%;`

## Provenance and implementation state

Accepted evidence:

- [Proposal catalog and gesture contract](../../../../docs/design/2026-10-11-menu-coherence/PLAN_VISUAL.md)
- [Selected screenshot composition](../../../../docs/design/2026-10-11-menu-overlay/README.md)
- [Selected typography profile](../../../../docs/design/2026-10-11-icons-typography/accepted-profile.json)
- [Icon/motion research and all menu families](../../../../docs/design/2026-10-11-icons-typography/INVESTIGACION.md)
- [Earlier audit findings](../../../../docs/audits/2026-10-11-e2e-1830/AUDITORIA.md)

The design artifacts and comparator are implemented as local design material. The updated comparator's browser review, production styling, Space-only expansion, new double-click copy menu, real-terminal symbol fallback and native motion remain **NOT_DEMONSTRATED** at library creation. Existing content widgets still bind Enter and Space. Inspect current source when implementing; this paragraph is dated provenance, not a permanent claim about runtime state.

Prioritize the audit's stale mode header and inaccessible Settings in 80×24, then new-chat focus, onboarding height, rail preview height and critical translations when those are in the current task's scope. Do not expand a small visual task into unrelated fixes automatically.

When a later user-approved direction changes the standard, update the shared tokens/profile and relevant skill references together. Preserve earlier dated design evidence instead of rewriting it as if the new direction had always been accepted.
