"""Native clipboard composition; grants and receipts remain in ClipboardOwner."""
import os

if os.name == 'nt':
    from isycode.platform_windows_clipboard import (
        clipboard_helper_is_trusted as clipboard_helper_is_trusted,
        clipboard_subprocess_options as clipboard_subprocess_options,
        encode_text as encode_text, read_system_clipboard as read_system_clipboard,
        system_clipboard_command as system_clipboard_command,
        system_clipboard_reader as system_clipboard_reader)
else:
    from isycode.platform_posix_clipboard import (
        clipboard_helper_is_trusted as clipboard_helper_is_trusted,
        clipboard_subprocess_options as clipboard_subprocess_options,
        encode_text as encode_text, read_system_clipboard as read_system_clipboard,
        system_clipboard_command as system_clipboard_command,
        system_clipboard_reader as system_clipboard_reader)
