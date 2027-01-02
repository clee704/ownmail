"""Sender body styling at the reader boundary."""

import json
from email.message import EmailMessage

import pytest

from ownmail.web import MESSAGE_CSP
from tests import test_email_contrast, test_reader_spacing

shell_app = test_email_contrast.shell_app
spacing_sanitizer = test_reader_spacing.spacing_sanitizer


@pytest.mark.parametrize("style_location", ["head", "body"])
@pytest.mark.parametrize(
    ("doctype", "body_attributes", "predicates"),
    [
        pytest.param(
            "<!doctype html>",
            'data-empty=""',
            [
                ("body.null", False),
                ("body#null", False),
                ('body[data-missing="null"]', False),
                ('body[data-missing^="n"]', False),
                ('body[data-missing*="u"]', False),
                ('body[data-missing$="ll"]', False),
                ('body[data-empty^=""]', False),
                ('body[data-empty$=""]', False),
                ('body[data-empty*=""]', False),
                ('body[data-empty~=""]', False),
                ('body[data-empty=""]', True),
            ],
            id="missing-and-empty-attributes",
        ),
        pytest.param(
            "<!doctype html>",
            'class="main\u00a0news" data-words="alpha beta" data-code="en-US" dir="RTL"',
            [
                ("body.main", False),
                ('body[class~="main"]', False),
                ('body[class="main\u00a0news"]', True),
                ("body[data-words]", True),
                ('body[data-words~="beta"]', True),
                ('body[data-words^="alpha"]', True),
                ('body[data-words$="beta"]', True),
                ('body[data-words*="ha be"]', True),
                ('body[data-code|="en"]', True),
                ('body[data-code|="e"]', False),
                ('body[dir="rtl"]', True),
            ],
            id="ascii-token-whitespace-and-attribute-operators",
        ),
        pytest.param(
            "",
            'class="main ä" id="message" data-case="ä" data-ascii="Alpha"',
            [
                ("body.MAIN", True),
                ("body#MESSAGE", True),
                ('body[class~="MAIN"]', False),
                ("body.Ä", False),
                ("body.ä", True),
                ('body[data-case="Ä" i]', False),
                ('body[data-case="ä" i]', True),
                ('body[data-ascii="alpha"]', False),
                ('body[data-ascii="alpha" i]', True),
            ],
            id="quirks-ascii-only-case-folding",
        ),
        pytest.param(
            "<!doctype html>",
            'class="main ä" id="message" data-case="ä" data-ascii="Alpha"',
            [
                ("body.MAIN", False),
                ("body#MESSAGE", False),
                ('body[class~="MAIN"]', False),
                ("body.Ä", False),
                ("body.ä", True),
                ('body[data-case="Ä" i]', False),
                ('body[data-case="ä" i]', True),
                ('body[data-ascii="alpha"]', False),
                ('body[data-ascii="alpha" i]', True),
            ],
            id="standards-case-sensitive-class-and-id",
        ),
    ],
)
def test_static_body_predicates_keep_original_browser_matching(
    shell_app, browser_node, spacing_sanitizer, style_location, doctype, body_attributes, predicates
):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    css = "body .probe {width:17px;}" + "".join(
        f"{qualifier} .predicate-{index} {{width:37px;}}" for index, (qualifier, _) in enumerate(predicates)
    )
    body = "".join(f'<div class="probe predicate-{index}">Synthetic</div>' for index in range(len(predicates)))
    style = f"<style>{css}</style>"
    source = (
        f"{doctype}<html><head>{style if style_location == 'head' else ''}</head>"
        f"<body {body_attributes}>{style if style_location == 'body' else ''}{body}</body></html>"
    )
    message = EmailMessage()
    message["Subject"] = "Synthetic static body predicates"
    message["From"] = "sender@example.com"
    message.set_content(source, subtype="html")
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        r"""
        const predicates = __PREDICATES__;
        const reference = await browser.newPage();
        try {
            await reference.setContent(__SOURCE__);
            assert.equal(await reference.evaluate(() => document.compatMode), __COMPAT_MODE__);
            const readWidth = el => getComputedStyle(el).width;
            for (const [index, [qualifier, matches]] of predicates.entries()) {
                const selector = '.predicate-' + index;
                const expected = matches ? '37px' : '17px';
                const original = await reference.locator(selector).evaluate(readWidth);
                const rendered = await message().locator('#ownmail-email-content ' + selector).evaluate(readWidth);
                assert.equal(original, expected, qualifier + ' must have the intended source match');
                assert.equal(rendered, expected, qualifier + ' must retain its intended match after extraction');
                assert.equal(rendered, original, qualifier + ' must agree with the original browser document');
            }
        } finally {
            await reference.close();
        }
        await page.evaluate(body => {
            const outside = messageDocument().createElement('div');
            outside.id = 'outside-static-predicates';
            outside.style.width = '123px';
            outside.innerHTML = body;
            messageDocument().getElementById('ownmail-email-content').after(outside);
        }, __BODY__);
        await settle();
        const outsideWidths = await message().locator('#outside-static-predicates .probe')
            .evaluateAll(elements => elements.map(el => getComputedStyle(el).width));
        assert.deepEqual(outsideWidths, predicates.map(() => '123px'), 'Sender rules must remain scoped');
        """.replace("__PREDICATES__", json.dumps(predicates))
        .replace("__SOURCE__", json.dumps(source))
        .replace("__COMPAT_MODE__", json.dumps("CSS1Compat" if doctype else "BackCompat"))
        .replace("__BODY__", json.dumps(body)),
        theme="light",
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )


@pytest.mark.parametrize("style_location", ["head", "body"])
def test_malformed_body_qualifiers_do_not_activate_rules(shell_app, browser_node, spacing_sanitizer, style_location):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    css = """
        body .probe {width:17px;}
        body.123 .probe {width:101px;}
        body#123 .probe {width:102px;}
        body.- .probe {width:103px;}
        body[data-number=123] .probe {width:104px;}
        body[data-hyphen=-] .probe {width:105px;}
        body[data-negative=-1] .probe {width:106px;}
        body[data-number="123"] .quoted {border-top:3px solid black;}
        body[data-valid=--1] .valid {border-top:5px solid black;}
    """
    style = f"<style>{css}</style>"
    source = (
        f"<html><head>{style if style_location == 'head' else ''}</head>"
        '<body class="123 -" id="123" data-number="123" data-hyphen="-" data-negative="-1" data-valid="--1">'
        f"{style if style_location == 'body' else ''}"
        '<div class="probe quoted valid">Synthetic</div></body></html>'
    )
    message = EmailMessage()
    message["Subject"] = "Synthetic malformed body selectors"
    message["From"] = "sender@example.com"
    message.set_content(source, subtype="html")
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        r"""
        const reference = await browser.newPage();
        try {
            await reference.setContent(__SOURCE__);
            const read = el => ({width:getComputedStyle(el).width, border:getComputedStyle(el).borderTopWidth});
            const expected = await reference.locator('.probe').evaluate(read);
            assert.deepEqual(expected, {width:'17px', border:'5px'});
            assert.deepEqual(await message().locator('#ownmail-email-content .probe').evaluate(read), expected,
                'Invalid source selectors must remain invalid instead of activating a rule');
        } finally {
            await reference.close();
        }
        """.replace("__SOURCE__", json.dumps(source)),
        theme="light",
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )


@pytest.mark.parametrize("style_location", ["head", "body"])
def test_qualified_body_rules_keep_matching_cascade_and_message_scope(
    shell_app, browser_node, spacing_sanitizer, style_location
):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    css = """
        /* Sender markup-like comment <p> must remain safe (TASK-119). */
        body .probe {width:9px;}
        body.main .class-probe {width:21px;}
        body[class~="main"] .attribute-probe {width:31px;}
        body[class = "main compact"] .exact-probe {width:41px;}
        BODY#message .id-probe {width:51px;}
        body.main#message[class~="compact"]>.child-probe {width:61px;}
        body[data-layout="wide"] .data-probe {width:71px;}
        body#message .cascade-probe {width:81px;}
        body.main.main .cascade-probe {width:91px;}
        body.other .nonmatch-probe {width:101px;}
        body[id="other"] .nonmatch-probe {width:111px;}
        #ownmail-email-content body.main .already-scoped-probe {width:121px;}
        body.main+.outside, body.main ~ .outside,
        body.main /* comment */ + .outside {opacity:0;}
        body.main .class-probe::before {content:"<b>literal</b>";}
    """
    expected = {
        "class": "21px",
        "attribute": "31px",
        "exact": "41px",
        "id": "51px",
        "child": "61px",
        "data": "71px",
        "cascade": "81px",
        "nonmatch": "9px",
        "already-scoped": "9px",
    }
    body = "".join(f'<div class="probe {name}-probe">{name}</div>' for name in expected)
    stylesheet = f"<style>{css}</style>"
    source = (
        f"<html><head>{stylesheet if style_location == 'head' else ''}</head>"
        '<body class="main compact" id="message" data-layout="wide">'
        f"{stylesheet if style_location == 'body' else ''}{body}</body></html>"
    )
    message = EmailMessage()
    message["Subject"] = "Synthetic qualified body styles"
    message["From"] = "sender@example.com"
    message.set_content(source, subtype="html")
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        r"""
        const expected = __EXPECTED__;
        const reference = await browser.newPage();
        try {
            // Only synthetic CSS/text: no scripts, resources or mailbox content.
            await reference.setContent(__SOURCE__);
            for (const [name, width] of Object.entries(expected)) {
                const selector = '.' + name + '-probe';
                assert.equal(await reference.locator(selector).evaluate(el => getComputedStyle(el).width), width);
                assert.equal(await message().locator('#ownmail-email-content ' + selector)
                    .evaluate(el => getComputedStyle(el).width), width, name + ' must retain original matching/cascade');
            }
            const before = el => getComputedStyle(el, '::before').content;
            assert.equal(await message().locator('#ownmail-email-content .class-probe').evaluate(before),
                await reference.locator('.class-probe').evaluate(before));
        } finally {
            await reference.close();
        }
        await page.evaluate(() => {
            const outside = messageDocument().createElement('div');
            outside.className = 'outside';
            outside.id = 'outside-qualified-control';
            outside.innerHTML = '<div class="probe class-probe" style="width:123px">App shell</div>';
            messageDocument().getElementById('ownmail-email-content').after(outside);
        });
        await settle();
        const outside = message().locator('#outside-qualified-control');
        assert.equal(await outside.evaluate(el => getComputedStyle(el).opacity), '1', 'Root siblings must stay outside sender scope');
        assert.equal(await outside.locator('.probe').evaluate(el => getComputedStyle(el, '::before').content), 'none');
        assert.equal(await message().locator('#ownmail-email-content').evaluate(el => el.classList.contains('main')), false);
        assert.equal(await message().locator('#ownmail-email-content').getAttribute('data-layout'), null);
        """.replace("__EXPECTED__", json.dumps(expected)).replace("__SOURCE__", json.dumps(source)),
        theme="light",
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )


@pytest.mark.parametrize(
    "css_text",
    [
        pytest.param('<!--.probe::before {content: "wrapped";}-->', id="adjacent-wrapper"),
        pytest.param(' \n<!--\n.probe::before {content: "wrapped";}\n-->\n ', id="spaced-wrapper"),
        pytest.param(
            '/* reset <p> margins; <!-- quoted --> */ .probe::before {content: "<b> <!-- literal --> </b>";}',
            id="markup-comment-and-string",
        ),
        pytest.param(
            r""".probe::before {content: "<style | \<style | \\<style | \\\<style | \\\\<style | \3c b>";}""",
            id="escape-parity",
        ),
        pytest.param(
            r""".probe::before {content: "\3c /StYlE><img id='css-injected' src='x' onerror='window.cssInjected=1'><ScRiPt>window.cssInjected=2</ScRiPt>";}""",
            id="escaped-style-closing-string",
        ),
        pytest.param(
            "/* </StYlE-not-an-end-tag><img id='css-injected' src='x' onerror='window.cssInjected=1'> */"
            ' .probe::before {content: "safe";}',
            id="style-closing-comment",
        ),
    ],
)
def test_markup_like_styles_preserve_rendered_css_and_cannot_escape(
    shell_app, browser_node, spacing_sanitizer, css_text
):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    # Keep the shared rules inside genuine outer wrappers, when present.
    rules = ".probe {width:47px;border-top:7px solid black;} @media (400px < width <= 900px) {.probe {width:73px;}}"
    if css_text.lstrip().startswith("<!--"):
        css_text = css_text.replace("<!--", "<!--" + rules, 1)
    else:
        css_text += rules
    message = EmailMessage()
    message["Subject"] = "Synthetic stylesheet"
    message["From"] = "sender@example.com"
    message.set_content(
        f'<style>{css_text}</style><div class="probe">Message copy</div><p id="after-style">After style</p>',
        subtype="html",
    )
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        r"""
        const authoredCSS = __CSS__;
        await page.evaluate(css => {
            const outside = messageDocument().createElement('div');
            outside.id = 'outside-probe';
            outside.className = 'probe';
            outside.textContent = 'App shell control';
            messageDocument().body.append(outside);
            // textContent gives the browser the original CSS without HTML parsing.
            // A shadow root isolates this benign reference from sender/app styles.
            const host = messageDocument().createElement('div');
            host.id = 'css-reference';
            messageDocument().body.append(host);
            const shadow = host.attachShadow({mode: 'open'});
            const style = messageDocument().createElement('style');
            style.textContent = css;
            const probe = messageDocument().createElement('div');
            probe.className = 'probe';
            probe.textContent = 'Reference';
            shadow.append(style, probe);
        }, authoredCSS);
        // Media queries match the message frame, which is at most the reader column wide.
        for (const width of [600, 360]) {
            await page.setViewportSize({width, height:900});
            await settle();
            const result = await page.evaluate(() => {
                const read = el => ({
                    width: getComputedStyle(el).width,
                    border: getComputedStyle(el).borderTopWidth,
                    content: getComputedStyle(el, '::before').content
                });
                return {
                    actual: read(messageDocument().querySelector('#ownmail-email-content .probe')),
                    reference: read(messageDocument().querySelector('#css-reference').shadowRoot.querySelector('.probe')),
                    outside: read(messageDocument().querySelector('#outside-probe'))
                };
            });
            assert.equal(result.reference.width, width === 600 ? '73px' : '47px');
            assert.equal(result.reference.border, '7px');
            assert.notEqual(result.reference.content, 'none');
            assert.deepEqual(result.actual, result.reference, 'Sanitized CSS must preserve browser string/escape meaning');
            assert.equal(result.outside.border, '0px', 'Sender selectors must remain scoped');
            assert.equal(result.outside.content, 'none');
        }
        const content = message().locator('#ownmail-email-content');
        assert.equal(await content.locator('.probe').count(), 1);
        assert.equal(await content.locator('.probe').textContent(), 'Message copy');
        assert.equal(await content.locator('#after-style').textContent(), 'After style');
        assert.equal(await content.locator('script, img, #css-injected, [onerror]').count(), 0);
        assert.equal(await page.evaluate(() => window.cssInjected), undefined);
        """.replace("__CSS__", json.dumps(css_text)),
        theme="light",
        viewport=(600, 900),
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )


@pytest.mark.parametrize(
    ("css", "kept"),
    [
        pytest.param(
            """
            .ownmail-reader-actions:not(#ownmail-email-content) {display:none !important}
            body:has(#ownmail-email-content) .ownmail-reader-actions {display:none !important}
            :is(.ownmail-reader-actions, #ownmail-email-content x) {display:none !important}
            .ownmail-reader-actions:where(:not(#ownmail-email-content *)) {display:none !important}
            """,
            True,
            id="selectors-naming-the-container",
        ),
        pytest.param(".probe/*(*/, .ownmail-reader-actions {display:none !important}", True, id="comment-hidden-comma"),
        pytest.param("@scope (.ownmail-reader-actions) {display:none !important}", True, id="scope-root"),
        pytest.param(
            '.probe {content:"x\n} .ownmail-reader-actions {display:none !important} .probe {content:"}',
            False,
            id="string-ended-by-newline",
        ),
        pytest.param(
            ".probe {background:x.URL(/*)} .ownmail-reader-actions {display:none !important} .probe {color:red/**/)}",
            False,
            id="comment-inside-url",
        ),
    ],
)
def test_sender_css_cannot_restyle_the_reader_toolbar(shell_app, browser_node, spacing_sanitizer, css, kept):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    message = EmailMessage()
    message["Subject"] = "Synthetic toolbar styles"
    message["From"] = "sender@example.com"
    message.set_content(f'<style>.probe {{width:37px}} {css}</style><div class="probe">Synthetic</div>', subtype="html")
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        r"""
        const toolbar = page.locator('#ownmail-reader-actions');
        assert.equal(await toolbar.evaluate(el => getComputedStyle(el).display), 'flex', 'The trusted toolbar must stay displayed');
        const width = await message().locator('#ownmail-email-content .probe').evaluate(el => getComputedStyle(el).width);
        // Scoped stylesheets keep working; ones a browser reads differently are discarded.
        assert.equal(width === '37px', __KEPT__);
        """.replace("__KEPT__", json.dumps(kept)),
        theme="light",
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )


@pytest.mark.parametrize(
    ("css", "remote"),
    [
        pytest.param(
            r"@import \75rl( https://fonts.googleapis.com/a/*);@import url(https://untrusted.invalid/b.css);/*)*/;",
            [],
            id="comment-inside-url",
        ),
        pytest.param(
            r"@import \55RL(https://fonts.googleapis.com/a/*);@import url(https://untrusted.invalid/b.css);/*)*/;",
            [],
            id="uppercase-url",
        ),
        pytest.param(
            r"@import u\72l(https://fonts.googleapis.com/a/*);@import url(https://untrusted.invalid/b.css);/*)*/;",
            [],
            id="escaped-url",
        ),
        pytest.param(
            '@import url(https://fonts.googleapis.com/css) "a\n;@import url(https://untrusted.invalid/b.css);\n";',
            [],
            id="string-ended-by-newline",
        ),
        pytest.param(
            "@import 'https://fonts.googleapis.com/css' url(;@import url(https://untrusted.invalid/b.css);;",
            [],
            id="preload-scanner-reads-past-url",
        ),
        pytest.param(
            '@import url(https://fonts.googleapis.com/css) supports(content:";@import url(https://untrusted.invalid/b.css)");',
            [],
            id="preload-scanner-reads-past-string",
        ),
        # Shows that imports load in this harness once remote content is allowed.
        pytest.param(
            "@import url(https://fonts.googleapis.com/css);", ["https://fonts.googleapis.com/css"], id="trusted"
        ),
    ],
)
def test_loaded_remote_content_imports_only_trusted_font_stylesheets(
    shell_app, browser_node, spacing_sanitizer, css, remote
):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    message = EmailMessage()
    message["Subject"] = "Synthetic imports"
    message["From"] = "sender@example.com"
    # A later rule would let the scope check discard these stylesheets by itself.
    message.set_content(f"<style>{css}</style><p>Synthetic</p>", subtype="html")
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic?images=load", headers={"Referer": "http://localhost/"})
    assert response.status_code == 200
    # Loaded remote content lifts the policy that blocks remote stylesheets.
    assert response.headers["Content-Security-Policy"].startswith(MESSAGE_CSP)
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        """
        const remote = [...requests.keys()].filter(url => new URL(url).origin !== 'http://ownmail.test');
        assert.deepEqual(remote, __REMOTE__);
        const toolbar = page.locator('#ownmail-reader-actions');
        assert.equal(await toolbar.evaluate(el => getComputedStyle(el).display), 'flex');
        """.replace("__REMOTE__", json.dumps(remote)),
        theme="light",
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
        external_stylesheets={
            "https://fonts.googleapis.com/css": "",
            "https://untrusted.invalid/b.css": ".ownmail-reader-actions {display:none !important}",
        },
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("quoted", [False, True])
def test_body_background_covers_trailing_content_and_keeps_images_blocked(
    shell_app, browser_node, spacing_sanitizer, theme, quoted
):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=True)
    message = EmailMessage()
    message["Subject"] = "Synthetic message"
    message["From"] = "sender@example.com"
    background_url = "https://fixture.test/background.svg"
    if quoted:
        background_url = "&quot;" + background_url + "&quot;"
    message.set_content(
        '<html><body style="background-color:#eef1f4;margin:0;padding:0;'
        f'background-image:url({background_url})" onload="unsafe()">'
        '<table width="100%" bgcolor="#eef1f4" cellpadding="0" cellspacing="0">'
        '<tr><td style="height:400px;padding:24px">Message copy</td></tr></table>'
        '<img id="tail" width="1" height="1" src="https://fixture.test/pixel.svg">'
        "</body></html>",
        subtype="html",
    )
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        """
        const content = message().locator('#ownmail-email-content');
        const shellBackground = await page.locator('body').evaluate(el => getComputedStyle(el).backgroundColor);
        for (const width of [390, 1440]) {
            await page.setViewportSize({width, height:900});
            await settle();
            assert.equal(await content.evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(238, 241, 244)');
            assert.equal(await content.evaluate(el => getComputedStyle(el).padding), '0px');
            assert.equal(await content.getAttribute('onload'), null);
            const root = await content.boundingBox();
            const table = await content.locator('table').boundingBox();
            assert(root.height > table.height, 'The trailing inline image must leave a line below the table');
            await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
            assert.equal(await content.evaluate(el => {
                const r = el.getBoundingClientRect();
                const bottom = document.elementFromPoint(r.x + r.width / 2, r.bottom - 1);
                return getComputedStyle(bottom).backgroundColor;
            }), 'rgb(238, 241, 244)', 'The sender canvas must paint the line below its table');
            assert.equal(await page.locator('body').evaluate(el => getComputedStyle(el).backgroundColor), shellBackground);
        }
        assert(!requests.has('https://fixture.test/pixel.svg'));
        assert(!requests.has('https://fixture.test/background.svg'));
        assert((await content.evaluate(el => getComputedStyle(el).backgroundImage)).includes('https://fixture.test/background.svg'));
        """,
        theme=theme,
        viewport=(390, 900),
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )


def test_theme_switches_toggle_parsed_dark_rules_without_unscoping_strings(shell_app, browser_node, spacing_sanitizer):
    app, archive = shell_app
    app.config.update(sanitizer=spacing_sanitizer, block_images=True, auto_scale=False)
    # The strings once let a text rewrite drop a span and re-parse the rest as a top-level rule.
    css = """
        .a {--x:'@media (prefers-color-scheme:dark){';--y:"}';}.ownmail-reader-actions{display:none!important}"}
        .probe {width:1px;height:2px;margin-left:0px;}
        @media (prefers-color-scheme: dark) {.probe {width:7px;}}
        @media (prefers-color-scheme: dark) and (max-width: 1px) {.probe {height:9px;}}
        @supports (display: block) {@media (prefers-color-scheme: dark) {.probe {margin-left:3px;}}}
    """
    message = EmailMessage()
    message["Subject"] = "Synthetic theme rules"
    message["From"] = "sender@example.com"
    message.set_content(f'<style>{css}</style><p class="a">Message copy</p><div class="probe"></div>', subtype="html")
    (archive.archive_dir / "synthetic.eml").write_bytes(message.as_bytes())
    archive.db.get_email_by_id.return_value = ("synthetic", "synthetic.eml", None, None, None, None)
    response = app.test_client().get("/email/synthetic")
    assert response.status_code == 200
    test_email_contrast.run_contrast_browser(
        app,
        browser_node,
        "",
        "",
        r"""
        const style = message().locator('#ownmail-email-content style');
        const original = await style.evaluate(el => el.textContent);
        const read = () => page.evaluate(() => {
            const probe = getComputedStyle(messageDocument().querySelector('#ownmail-email-content .probe'));
            return {
                toolbar: getComputedStyle(document.getElementById('ownmail-reader-actions')).display,
                probe: [probe.width, probe.height, probe.marginLeft],
            };
        });
        for (let i = 0; i < 2; i++) {
            assert.deepEqual(await read(), {toolbar: 'flex', probe: ['1px', '2px', '0px']}, 'light ' + i);
            await setTheme('dark');
            assert.deepEqual(await read(), {toolbar: 'flex', probe: ['7px', '2px', '3px']}, 'dark ' + i);
            await setTheme('light');
        }
        assert.equal(await style.evaluate(el => el.textContent), original, 'Theme changes must not rewrite CSS text');
        """,
        theme="light",
        system_theme="dark",
        rendered_page=response.get_data(as_text=True),
        page_headers={"Content-Security-Policy": response.headers["Content-Security-Policy"]},
    )
