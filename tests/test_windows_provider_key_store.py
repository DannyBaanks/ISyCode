"""Windows privacy regressions for the legacy provider-key file fallback."""
from __future__ import annotations

import os

import pytest

from isycode.config import ConfigurationError, credential_state, load_api_key, save_api_key
from isycode.platform_storage import storage


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows provider-key ACL contract")


def _select_file_store(monkeypatch, target) -> None:
    monkeypatch.setenv("ISYCODE_PROVIDER", "openai")
    monkeypatch.setenv("ISYMOTRON_KEY_STORE", str(target))
    for name in ("OPENAI_API_KEY", "ISYMOTRON_API_KEY", "ISYMOTRON_API_KEY_FILE"):
        monkeypatch.delenv(name, raising=False)


def test_windows_key_store_roundtrip_is_private(tmp_path, monkeypatch):
    target = tmp_path / "config" / "isymotron" / "keys.env"
    _select_file_store(monkeypatch, target)

    assert save_api_key("openai", "fixture-provider-key") == target
    assert storage.private(target.parent)
    assert storage.private(target)
    assert credential_state("openai") == "stored"
    assert load_api_key("openai") == "fixture-provider-key"


def test_windows_key_store_repairs_user_owned_permissive_acls(tmp_path, monkeypatch):
    import win32security as security

    target = tmp_path / "config" / "isymotron" / "keys.env"
    storage.ensure_directory(target.parent)
    target.write_text("OPENAI_API_KEY=old-fixture-key\n", encoding="utf-8")
    storage.protect(target)
    everyone = security.CreateWellKnownSid(security.WinWorldSid, None)
    for path in (target.parent, target):
        acl = security.ACL()
        acl.AddAccessAllowedAce(security.ACL_REVISION, 0x1F01FF, everyone)
        security.SetNamedSecurityInfo(
            str(path), security.SE_FILE_OBJECT,
            security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
            None, None, acl, None,
        )
        assert not storage.private(path)
    _select_file_store(monkeypatch, target)

    save_api_key("openai", "replacement-fixture-key")

    assert storage.private(target.parent)
    assert storage.private(target)
    assert load_api_key("openai") == "replacement-fixture-key"


@pytest.mark.parametrize("reparse_component", ["parent", "target"])
def test_windows_key_store_rejects_reparse_chain(
        tmp_path, monkeypatch, make_directory_link, reparse_component):
    outside = tmp_path / "outside"
    storage.ensure_directory(outside)
    outside_store = outside / "keys.env"
    outside_store.write_text("OPENAI_API_KEY=outside-fixture-key\n", encoding="utf-8")
    storage.protect(outside_store)

    if reparse_component == "parent":
        link = tmp_path / "linked-config"
        make_directory_link(link, outside)
        target = link / "keys.env"
    else:
        parent = tmp_path / "config" / "isymotron"
        storage.ensure_directory(parent)
        link = parent / "keys.env"
        make_directory_link(link, outside)
        target = link
    _select_file_store(monkeypatch, target)

    try:
        with pytest.raises(ConfigurationError):
            load_api_key("openai")
        with pytest.raises(ConfigurationError):
            save_api_key("openai", "replacement-fixture-key")
        assert outside_store.read_text(encoding="utf-8") == \
            "OPENAI_API_KEY=outside-fixture-key\n"
    finally:
        link.rmdir()


def test_windows_key_store_read_is_bounded(tmp_path, monkeypatch):
    target = tmp_path / "config" / "isymotron" / "keys.env"
    storage.ensure_directory(target.parent)
    target.write_bytes(b"A" * (256 * 1024 + 1))
    storage.protect(target)
    _select_file_store(monkeypatch, target)

    with pytest.raises(ConfigurationError, match="bounded|size limit"):
        load_api_key("openai")
    assert credential_state("openai") == "unavailable"
