"""Navigate the responsive shell through the same controls as the reader."""

from __future__ import annotations


def open_pages(page) -> None:
    """Reach the arranged menu from either the chat list or a closed drawer."""
    page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack")
    if page.locator(".hamburger-btn").is_visible():
        if not page.locator(".sidebar.mobile-open").count():
            page.locator(".hamburger-btn").click()
        page.wait_for_function("""() => {
            const r = document.querySelector('.sidebar.mobile-open')?.getBoundingClientRect();
            return r && r.left >= 0 && r.right <= innerWidth;
        }""")
        assert page.locator("aside.mobile-open").count() == 1
    if page.locator("#view-pages").is_visible():
        page.locator(".shell-views button").first.click()
    page.locator(".sidebar .nav-links").wait_for(state="visible")


def open_settings(page, tab="account") -> None:
    page.wait_for_function("() => !!document.querySelector('.sidebar')?._x_dataStack")
    if page.locator(".hamburger-btn").is_visible() and not page.locator(".sidebar.mobile-open").count():
        page.locator(".hamburger-btn").click()
    page.locator("#view-settings").click()
    page.locator("#settings-tab-" + tab).click()
    page.wait_for_function("location.pathname === '/settings'", timeout=30000)



def single_menu(page):
    """Count visible navigation columns. Nested groups belong to their owning sidebar."""
    return page.evaluate("""() => {
        const visible = el => {
            const r = el.getBoundingClientRect();
            return r.width && r.height && r.right > 0 && r.left < innerWidth &&
                getComputedStyle(el).visibility !== 'hidden';
        };
        const sides = [...document.querySelectorAll('aside.sidebar')].filter(visible);
        const candidates = document.querySelectorAll(
            'nav,.xr-menu,.settings-nav,[role=navigation],[role=tablist][aria-orientation=vertical]');
        for (const el of candidates) {
            if (!visible(el) || sides.some(side => side.contains(el))) continue;
            const style = getComputedStyle(el);
            if (el.matches('nav.settings-nav,.xr-menu,[aria-orientation=vertical]') ||
                style.flexDirection === 'column' || el.offsetHeight > el.offsetWidth) sides.push(el);
        }
        return sides.length <= 1;
    }""")
