"""Exercise the shipped extension on synthetic order and ChatGPT pages in a fresh Chromium profile."""
import base64
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

OPS = 'https://warmistry-ops-v3wj.onrender.com'
CHAT = 'https://chatgpt.com/'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAFklEQVR4nGOI1FQnCTGMahjVMHw1AAAMPakBg767LwAAAABJRU5ErkJggg==')
EXT = Path(__file__).resolve().parents[1] / 'app/chat_extension'


def order_page(number):
    base = f'{OPS}/orders/{number}/items/{number}/chat-reference/front/'
    photo = (f'<input type="checkbox" checked data-chat-photo value="{base}{"a"*64}?version=test">'
             if number == '1' else '')
    return f'''<section class="chat-handoff"><details><summary>Sources</summary>
        <textarea data-chat-prompt>WARMISTRY TEST {number}\nPet sample {number}</textarea>
        {photo}
        <input type="file" data-chat-mask><input type="file" multiple data-chat-local>
        <a data-chat-layout href="{base}layout?version=test">Layout</a></details>
        <button hidden data-chat-launch>Launch</button><button data-chat-copy-image>Copy image</button>
        <span data-chat-status></span></section><script src="/static/app.js"></script>'''


def chat_page(mode, occupied):
    editor = ('<textarea id="mobile-composer-prompt"></textarea>' if mode == 'mobile'
              else '<div id="prompt-textarea" contenteditable="true">' + ('Other draft' if occupied else '') + '</div>')
    picker = ('<input type="file" id="octane-mobile-composer-files-input" multiple>'
              '<input type="file" id="octane-mobile-composer-photos-input" multiple accept="image/*">'
              if mode == 'mobile' else '<input type="file" id="upload-files" multiple accept="image/*">')
    return f'''<form data-mode="{mode}">{editor}{picker}<button>Send</button>
      <div aria-label="Attached images" id="attached"></div></form>''' + '''<script>
      const form=document.querySelector('form'), mode=form.dataset.mode;
      form.onsubmit=e=>{e.preventDefault();document.body.dataset.sent='yes'};
      const input=document.querySelector(mode==='mobile' ? '#octane-mobile-composer-photos-input' : '#upload-files');
      function previews(files) {
        if(mode==='ignore') return;
        if(mode==='partial') files=files.slice(0,1);
        setTimeout(()=>{
          for (const f of files) {
            const tile=document.createElement('button');
            tile.type='button';tile.setAttribute('aria-label', 'Remove file: '+f.name);
            const img=new Image();img.alt=f.name;img.src=URL.createObjectURL(f);tile.append(img);
            document.getElementById('attached').append(tile);
          }
        },250);
      }
      if(mode==='paste') {
        input.remove();
        form.addEventListener('paste',e=>previews([...e.clipboardData.files]));
      } else {
        input.onchange=e=>{
          const files=[...e.target.files];input.value='';
          if(mode==='mobile' && !input.dataset.inputEvent) return;
          previews(files);
        };
        input.oninput=()=>{input.dataset.inputEvent='1'};
      }
    </script>'''


def attachment_names(page):
    return page.locator('#attached img').evaluate_all('(images) => images.map(img => img.alt)')


def run():
    with tempfile.TemporaryDirectory() as profile, sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(profile, channel='chromium', headless=True,
            args=[f'--disable-extensions-except={EXT}',f'--load-extension={EXT}'])
        occupied = False
        mode = "desktop"
        refreshed = []
        def intercept(route):
            url = route.request.url
            if url == CHAT:
                html = chat_page(mode, occupied)
                route.fulfill(content_type='text/html; charset=utf-8',body=html)
            elif url == OPS+'/static/app.js':
                route.fulfill(content_type='application/javascript; charset=utf-8',path=EXT.parent/'static/app.js')
            elif url.startswith(OPS+'/orders/') and '/chat-reference/' in url:
                route.fulfill(content_type='image/png',body=PNG)
            elif url == OPS+'/orders/3/ai-sources?draft=1' and route.request.method == 'POST':
                assert route.request.post_data == 'csrf=fixture'
                refreshed.append(True)
                route.fulfill(content_type='application/json',body='{}')
            elif url.startswith(OPS+'/orders/3'):
                page = order_page('3').replace('class="chat-handoff"', 'class="chat-handoff" data-chat-item="3" data-chat-area="front" data-chat-refresh="fixture"')
                if refreshed:
                    base = OPS+'/orders/3/items/3/chat-reference/front/'
                    page = page.replace('WARMISTRY TEST 3','UPDATED TEMPLATE').replace('<textarea data-chat-prompt>',
                        '<input checked type="checkbox" data-chat-photo value="'+base+'a'*64+'?version=test"><textarea data-chat-prompt>')
                route.fulfill(content_type='text/html; charset=utf-8',body=page)
            elif url in (OPS+'/orders/1',OPS+'/orders/2'):
                route.fulfill(content_type='text/html; charset=utf-8',body=order_page(url[-1]))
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
            expect(source.locator('[data-chat-status]')).to_contain_text('Draft ready',timeout=20000)
            expect(target.locator('#prompt-textarea')).to_have_text(f'WARMISTRY TEST {number} Pet sample {number}', use_inner_text=True)
            expected_files = 'customer-1.png,teeinblue.png' if number == 1 else 'teeinblue.png'
            assert attachment_names(target) == expected_files.split(',')
            assert target.locator('body').get_attribute('data-sent') is None
            target.reload()
            expect(target.locator('#prompt-textarea')).to_be_empty()
        expect(unrelated.locator('#prompt-textarea')).to_have_text('Existing draft')
        missing = browser.new_page()
        missing.goto(OPS+'/orders/3')
        with browser.expect_page() as opened:
            missing.locator('[data-chat-launch]').click()
        ready = opened.value
        expect(missing.locator('[data-chat-status]')).to_contain_text('Draft ready',timeout=20000)
        expect(ready.locator('#prompt-textarea')).to_have_text('UPDATED TEMPLATE Pet sample 3',use_inner_text=True,timeout=20000)
        assert attachment_names(ready) == ['customer-1.png','teeinblue.png']
        assert refreshed == [True] and ready.locator('body').get_attribute('data-sent') is None
        # A product with an ambiguous photo window must stay on the staff order.
        missing.locator('.chat-handoff').evaluate("p => p.setAttribute('data-chat-needs-window','')")
        before = len(browser.pages)
        missing.locator('[data-chat-launch]').click()
        expect(missing.locator('[data-chat-status]')).to_contain_text('needs a photo mask')
        assert len(browser.pages) == before
        # An optional locally supplied original and mask still belong to this face.
        photo = {'name':'photo.png','mimeType':'image/png','buffer':PNG}
        source.locator('[data-chat-local]').set_input_files([photo] * 5)
        tab_count = len(browser.pages)
        source.locator('[data-chat-launch]').click()
        expect(source.locator('[data-chat-status]')).to_contain_text('up to four original customer photos')
        assert len(browser.pages) == tab_count
        source.locator('[data-chat-local]').set_input_files(photo)
        source.locator('[data-chat-mask]').set_input_files(photo)
        with browser.expect_page() as opened:
            source.locator('[data-chat-launch]').click()
        target = opened.value
        target.wait_for_url(CHAT)
        expect(source.locator('[data-chat-status]')).to_contain_text('Draft ready', timeout=20000)
        assert attachment_names(target) == ['customer-1.png','teeinblue.png','print-mask.png']
        assert target.locator('body').get_attribute('data-sent') is None
        occupied = True
        with browser.expect_page() as opened:
            source.locator('[data-chat-launch]').click()
        opened.value.wait_for_url(CHAT)
        expect(source.locator('[data-chat-status]')).to_contain_text('Draft incomplete',timeout=20000)
        expect(opened.value.locator('#prompt-textarea')).to_have_text('Other draft')
        expect(opened.value.locator('#attached')).to_be_empty()
        occupied = False
        source.locator('[data-chat-local]').set_input_files([])
        source.locator('[data-chat-mask]').set_input_files([])
        for mode in ('mobile','paste'):
            with browser.expect_page() as opened:
                source.locator('[data-chat-launch]').click()
            chat = opened.value
            chat.wait_for_url(CHAT)
            expect(source.locator('[data-chat-status]')).to_contain_text('Draft ready',timeout=25000)
            prompt = chat.locator('textarea' if mode == 'mobile' else '#prompt-textarea')
            if mode == 'mobile':
                expect(prompt).to_have_value('WARMISTRY TEST 2\nPet sample 2')
            else:
                expect(prompt).to_contain_text('WARMISTRY TEST 2')
            assert attachment_names(chat) == ['teeinblue.png']
            assert chat.locator('body').get_attribute('data-sent') is None

        # A change event alone is insufficient. A partial upload must also leave the prompt empty.
        failures = []
        for mode, number in [('ignore',2), ('partial',1)]:
            case = browser.new_page()
            case.goto(f'{OPS}/orders/{number}')
            with browser.expect_page() as opened:
                case.locator('[data-chat-launch]').click()
            opened.value.wait_for_url(CHAT)
            failures.append((case, opened.value, number))
        for case, chat, number in failures:
            expect(case.locator('[data-chat-status]')).to_contain_text('Draft incomplete',timeout=30000)
            expect(chat.locator('#prompt-textarea')).to_be_empty()
            recovery = chat.locator('[role=status]')
            assert 'teeinblue.png' in recovery.inner_text(), (number, recovery.inner_text())
            expect(recovery.locator('a[download="teeinblue.png"]')).to_be_visible()
            assert attachment_names(chat) == ([] if number == 2 else ['customer-1.png'])
            assert chat.locator('body').get_attribute('data-sent') is None

        # Staff can recover from an older extension or an ignored upload using a real PNG clipboard item.
        browser.grant_permissions(['clipboard-read','clipboard-write'], origin=OPS)
        source.bring_to_front()
        source.locator('[data-chat-copy-image]').click()
        expect(source.locator('[data-chat-status]')).to_contain_text('Template image copied')
        assert source.evaluate("async () => (await navigator.clipboard.read()).some(item => item.types.includes('image/png'))")
        browser.close()
    print('Verified attachment previews, mobile composer, paste, ignored and partial uploads, and clipboard recovery.')


if __name__ == '__main__':
    run()
