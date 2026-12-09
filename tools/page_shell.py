"""page_shell.py — the site chrome every generated page wears.

Why this exists (2026-12-09): the card, guide, brand, vs, specs and divergence
generators each paste their own copy of the head links, header and footer, and
the three newer surface generators (/fit/, /under/, /aspect/ — 3,234 pages)
never got a copy at all: no site stylesheet, no logo, no search, no footer. A
reader landing there from search saw a bare default-font page that did not
look like AskMaddi. One module so a surface page is wrapped in the same chrome
the guide page renders (the reference: build_site's /gear-for/ template).

The retailer strip, disclosure and beacon stay in page_commerce; this module
only owns the frame around the page's own content.
"""

SEARCH_BOX = (
    '      <div class="search-box">\n'
    '        <input type="text" id="detail-search-input" placeholder="Search a product…" '
    "onkeydown=\"if(event.key==='Enter')document.getElementById('detail-search-button').click()\">\n"
    '        <button id="detail-search-button" '
    "onclick=\"location.href='/?q='+encodeURIComponent(document.getElementById('detail-search-input').value)\">"
    'Ask Maddi</button>\n'
    '      </div>\n'
)


def head_assets():
    """Icon + the two site stylesheets. Goes inside <head>, before any
    page-local <style> so a page's own component rules can refine them."""
    return ('<link rel="icon" type="image/png" href="/images/logo.png">\n'
            '<link rel="stylesheet" href="/css/maddi.css">\n'
            '<link rel="stylesheet" href="/css/cards-detail.css">\n')


def open_page():
    """Everything between <body …> and the page's own content: the container,
    the compact header (logo + search), and the article the content sits in."""
    return ('  <div class="container">\n'
            '    <header class="header-compact">\n'
            '      <a href="/" class="logo-title"><img src="/images/logo.png" '
            'alt="AskMaddi" class="site-logo">AskMaddi</a>\n'
            f'{SEARCH_BOX}'
            '    </header>\n'
            '    <article class="card-detail shell-body">\n')


def close_page():
    """Closes what open_page opened, with the site footer between."""
    return ('    </article>\n'
            '    <footer class="card-footer">\n'
            '      <a href="/">← Back to AskMaddi</a>\n'
            '      <span>·</span>\n'
            '      <a href="/mission.html">Our method</a>\n'
            '      <span>·</span>\n'
            '      <a href="/why.html">Why AskMaddi</a>\n'
            '      <span>·</span>\n'
            '      <a href="/deals/">Deals</a>\n'
            '    </footer>\n'
            '  </div>\n')
