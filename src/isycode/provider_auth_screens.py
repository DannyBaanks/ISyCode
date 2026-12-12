"""Login challenge UI: process-only, never appended to conversation history."""
import asyncio
from urllib.parse import urlsplit

from isycode.localization import tr
from isycode.provider_auth import ANTIGRAVITY_AUTH_HOSTS, AUTH_HOSTS
from isycode.tui_dialog import Dialog, DialogAction
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static


def _approved_login_url(value: object, *, allowed_hosts: tuple[str, ...] | None = None) -> str | None:
    """Return only official HTTPS sign-in URLs suitable for browser opening."""
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    hosts = allowed_hosts if allowed_hosts is not None else AUTH_HOSTS
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or parsed.hostname not in hosts
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443) or '\\' in value
                or any(char.isspace() for char in value)):
            return None
    except ValueError:
        return None
    return value


class SubscriptionLoginScreen(ModalScreen[str | None]):
    CSS = '''
    SubscriptionLoginScreen { align: center middle; background: #000000 65%; }
    #subscription-card { width: 90; max-width: 96%; height: 90%; padding: 0 1; border: solid #718291; background: #000000; }
    #subscription-copy { height: 1fr; }
    #subscription-copy Static { height: auto; margin-bottom: 1; }
    #subscription-actions { dock: bottom; height: 3; align-horizontal: right; }
    #subscription-actions Button { width: auto; min-width: 18; margin-left: 1; }
    #subscription-actions.chatgpt Button { min-width: 12; }
    '''
    BINDINGS = [Binding('escape','cancel','Cancel')]
    def __init__(self, challenge):
        super().__init__()
        self.challenge = challenge
        self.provider = challenge.get('provider', 'chatgpt')
        self.slot = challenge.get('slot') or 'primary'
        allowed_hosts = ((ANTIGRAVITY_AUTH_HOSTS[0],) if self.provider == 'antigravity'
                         else ('claude.com', 'claude.ai') if self.provider == 'claude' else AUTH_HOSTS)
        self.login_url = _approved_login_url(challenge.get('url'), allowed_hosts=allowed_hosts)
        self.browser_login = self.provider == 'chatgpt' and challenge.get('method') == 'browser'
        self.ready = asyncio.Event()
    def compose(self) -> ComposeResult:
        base_title = (tr('Sign in with Google Antigravity') if self.provider == 'antigravity'
                      else tr('Sign in with Claude') if self.provider == 'claude' else tr('Sign in with ChatGPT'))
        title = f'{base_title} [{self.slot}]' if self.slot and self.slot != 'primary' else base_title
        with Vertical(id='subscription-card', classes='isy-dialog'):
            yield Static(title, classes='isy-dialog-title', markup=False)
            with VerticalScroll(id='subscription-copy', classes='isy-dialog-body'):
                if self.browser_login:
                    yield Static(tr('Keep this window open on the same computer as your browser. Esc stops sign-in. If localhost refuses the connection, choose Device code.'), markup=False)
                elif self.challenge.get('user_code'):
                    yield Static(tr('Enter this one-use code: ')+self.challenge['user_code'], markup=False)
                else:
                    yield Static(tr('Open this official link in your browser. Browser login requires the browser on the same computer as ISyCode; use device code for remote/headless machines.'),markup=False)
                if self.login_url:
                    yield Static(self.login_url, id='subscription-url', markup=False)
                else:
                    yield Static(tr('Sign-in link failed safety validation; it will not be opened.'),
                                 id='subscription-url', markup=False)
                yield Static('', id='subscription-open-status', markup=False)
                yield Static(tr('Waiting for sign-in… Your plan determines available models and usage limits. This does not add API credits.'),markup=False)
            chatgpt = self.provider == 'chatgpt'
            with Horizontal(id='subscription-actions', classes='chatgpt' if chatgpt else ''):
                yield Button(tr('Open browser') if chatgpt else tr('Open sign-in in browser'),
                             id='subscription-open-link', disabled=self.login_url is None)
                if self.browser_login:
                    yield Button(tr('Device code'), id='subscription-device')
                yield Button(tr('Cancel') if chatgpt else tr('Cancel sign-in'), id='subscription-cancel')
    def on_mount(self):
        self.query_one('#subscription-cancel',Button).focus()
        self.ready.set()
    def on_button_pressed(self,event):
        event.stop()
        if event.button.id == 'subscription-open-link':
            if self.login_url:
                try:
                    self.app.open_url(self.login_url, new_tab=True)
                except Exception:
                    self.query_one('#subscription-open-status', Static).update(
                        tr('Could not open the browser. Copy the official URL and open it manually.'))
            return
        if self.browser_login and event.button.id == 'subscription-device':
            self.dismiss('device')
        if event.button.id == 'subscription-cancel':
            self.dismiss(None)
    def action_cancel(self): self.dismiss(None)


class AccountSlotScreen(Dialog):
    """Prompt for a new isolated subscription slot name (e.g. pro2, work)."""

    dialog_width = 'normal'
    dialog_height = 'fit'
    dialog_cancel_result = None
    dialog_default_action = 'account-slot-save'

    def __init__(self, provider_label: str, suggested: str = 'pro2') -> None:
        super().__init__()
        self.provider_label = provider_label
        self.suggested = suggested

    def dialog_heading(self) -> str:
        return tr('Add account slot · {provider}', provider=self.provider_label)

    def dialog_note(self) -> str:
        return tr('Short label (letters, digits, - or _). Credentials stay isolated in this slot.')

    def compose_body(self) -> ComposeResult:
        yield Input(value=self.suggested, placeholder='pro2', id='account-slot-input')

    def dialog_actions(self) -> tuple[DialogAction, ...]:
        return (
            DialogAction('account-slot-cancel', tr('Cancel')),
            DialogAction('account-slot-save', tr('Add & sign in'), variant='primary', focused=True),
        )

    def on_mount(self) -> None:
        field = self.query_one('#account-slot-input', Input)
        field.focus()
        field.cursor_position = len(field.value)

    def dismiss_action(self, action_id: str) -> None:
        if action_id == 'account-slot-save':
            self.dismiss(self.query_one('#account-slot-input', Input).value)
        else:
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == 'account-slot-input':
            self.dismiss(event.value)
