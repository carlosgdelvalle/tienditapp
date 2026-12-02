"""Owner console administration shell and responsive navigation regressions."""

from pathlib import Path


CONSOLE = (Path(__file__).resolve().parents[1] / "static" / "owner-console.html").read_text()


def test_console_identifies_as_admin_and_uses_desktop_sidebar():
    assert 'class="admin-brand"' in CONSOLE
    assert "Consola de administración" in CONSOLE
    assert "Operación y administración" in CONSOLE
    assert "body.authenticated header { position: fixed;" in CONSOLE
    assert "body.authenticated .store-nav { position: fixed;" in CONSOLE
    assert "body.authenticated #main-content { max-width: none; margin-left: 15rem;" in CONSOLE


def test_console_collapses_secondary_links_on_small_screens():
    assert "@media (max-width: 56rem)" in CONSOLE
    assert "body.authenticated header { position: static;" in CONSOLE
    assert "body.authenticated #main-content { margin-left: 0;" in CONSOLE
    assert "#nav-groups:not(.expanded) { display: none; }" in CONSOLE
    assert 'aria-controls="nav-groups" aria-expanded="false"' in CONSOLE
    assert "<summary>Operación</summary>" in CONSOLE
    assert "<summary>Administración</summary>" in CONSOLE


def test_console_activates_admin_shell_only_with_an_owner_session():
    assert "document.body.classList.add('authenticated')" in CONSOLE
    assert "document.body.classList.remove('authenticated')" in CONSOLE


def test_console_is_admin_only_and_does_not_include_a_cash_register():
    assert 'id="sale-form"' not in CONSOLE
    assert 'id="sale-product"' not in CONSOLE
    assert 'id="record-sale"' not in CONSOLE
    assert "pendingSale" not in CONSOLE
    assert "Las ventas se registran desde la app Android" in CONSOLE
    assert 'id="recent-sales-items"' in CONSOLE
    assert "/api/sales?limit=5&offset=0" in CONSOLE
    assert "method: 'POST', key: pending.key" not in CONSOLE
