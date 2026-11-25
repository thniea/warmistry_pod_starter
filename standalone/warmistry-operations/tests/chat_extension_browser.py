"""Exercise the shipped extension on synthetic order and ChatGPT pages in a fresh Chromium profile."""
import base64
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

OPS = 'https://warmistry-ops-v3wj.onrender.com'
CHAT = 'https://chatgpt.com/'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aGxkAAAAASUVORK5CYII=')
EXT = Path(__file__).resolve().parents[1] / 'app/chat_extension'


def order_page(number):
    base = f'{OPS}/orders/{number}/items/{number}/chat-reference/front/'
    return f'''<section class="chat-handoff"><details><summary>Sources</summary>
        <textarea data-chat-prompt>WARMISTRY TEST {number}\nPet sample {number}</textarea>
        <input type="checkbox" checked data-chat-photo value="{base}{'a'*64}?version=test">
        <input type="file" data-chat-mask><input type="file" multiple data-chat-local>
        <a data-chat-layout href="{base}layout?version=test">Layout</a></details>
        <button hidden data-chat-launch>Launch</button><span data-chat-status></span></section>'''


def chat_page():
    return '''<form><div id="prompt-textarea" contenteditable="true"></div>
       <input type="file" id="upload-files" multiple accept="image/*">
       <button>Send</button></form><div id="attached"></div><script>
       document.querySelector('form').onsubmit=e=>{e.preventDefault();document.body.dataset.sent='yes'};
       document.querySelector('input').onchange=e=>{document.querySelector('#attached').textContent=
         [...e.target.files].map(f=>f.name).join(',')};</script>'''


def run():
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(profile, channel='chromium', headless=True,
            args=[f'--disable-extensions-except={EXT}',f'--load-extension={EXT}'])
        occupied = False
        def intercept(route):
            url = route.request.url
            if url == CHAT:
                html = chat_page()
                if occupied:
                    html = html.replace('contenteditable="true"></div>', 'contenteditable="true">Other draft</div>')
                route.fulfill(content_type='text/html',body=html)
            elif url.startswith(OPS+'/orders/') and '/chat-reference/' in url:
                route.fulfill(content_type='image/png',body=PNG)
            elif url in (OPS+'/orders/1',OPS+'/orders/2'):
                route.fulfill(content_type='text/html',body=order_page(url[-1]))
            else:
                route.abort()
        browser.route('**/*',intercept)
        unrelated = browser.new_page()
        unrelated.goto(CHAT)
        unrelated.locator('#prompt-textarea').fill('Existing draft')
        launches = []
        for number in (1,2):
            source = browser.new_page()
            source.goto(f'{OPS}/orders/{number}')
            with browser.expect_page() as opened:
                source.locator('[data-chat-launch]').click()
            launches.append((number,source,opened.value))
        for number,source,target in launches:
            target.wait_for_url(CHAT)
            expect(source.locator('[data-chat-status]')).to_contain_text('Đã điền bản nháp',timeout=20000)
            expect(target.locator('#prompt-textarea')).to_have_text(f'WARMISTRY TEST {number} Pet sample {number}', use_inner_text=True)
            expect(target.locator('#attached')).to_have_text('customer-1.png,teeinblue.png')
            assert target.locator('body').get_attribute('data-sent') is None
            target.reload()
            expect(target.locator('#prompt-textarea')).to_be_empty()
        expect(unrelated.locator('#prompt-textarea')).to_have_text('Existing draft')
        occupied = True
        with browser.expect_page() as opened:
            source.locator('[data-chat-launch]').click()
        opened.value.wait_for_url(CHAT)
        expect(source.locator('[data-chat-status]')).to_contain_text('Chưa điền đủ',timeout=20000)
        expect(opened.value.locator('#prompt-textarea')).to_have_text('Other draft')
        expect(opened.value.locator('#attached')).to_be_empty()
        browser.close()
    print('Two isolated drafts prepared with both images; no send, no replay, existing chat preserved.')


if __name__ == '__main__':
    run()
