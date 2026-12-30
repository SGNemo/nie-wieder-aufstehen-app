"""python3 tools/phone.py app-debug.apk shots [older.apk]: with an older app it first plays that one and updates it. With --self the app has to update itself. Installs the app on a running emulator, plays with it and checks the basics.
Talks to the page over the WebView's debugging port, so it only works with debug builds."""
import base64, json, os, re, socket, struct, subprocess, sys, time, urllib.request, zlib
SELF = '--self' in sys.argv  # the given app updates itself to the version that its version.json names
if SELF: sys.argv.remove('--self')
APK, OUT, OLD = sys.argv[1], sys.argv[2], '' if SELF else (sys.argv + [''])[3]
APP = 'com.example.nieaufstehen.test'
os.makedirs(OUT, exist_ok=True)
bad = []


def adb(*a, raw=False):
    try: r = subprocess.run(['adb', *a], capture_output=True, timeout=60)
    except subprocess.TimeoutExpired as e: print('slow', a[:3], flush=True); return (e.stdout or b'') if raw else (e.stdout or b'').decode(errors='replace')
    return r.stdout if raw else (r.stdout + r.stderr).decode(errors='replace').strip()


def shot(name):
    open(f'{OUT}/{name}.png', 'wb').write(adb('exec-out', 'screencap', '-p', raw=True))


def small(name):
    """A picture a third of the size, right in the log."""
    b = adb('exec-out', 'screencap', raw=True); w, h = struct.unpack('<II', b[:8]); b = b[len(b) - w * h * 4:]
    rows = b''.join(b'\0' + b''.join(b[(y * w + x) * 4:(y * w + x) * 4 + 3] for x in range(0, w, 3)) for y in range(0, h, 3))
    part = lambda k, d: struct.pack('>I', len(d)) + k + d + struct.pack('>I', zlib.crc32(k + d))
    png = b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', (w + 2) // 3, (h + 2) // 3, 8, 2, 0, 0, 0)) + part(b'IDAT', zlib.compress(rows, 9)) + part(b'IEND', b'')
    t = base64.b64encode(png).decode()
    for i in range(0, len(t), 4000): print(f'PIC {name} {t[i:i + 4000]}')


def check(name, ok, seen=''):
    print('ok  ' if ok else 'FAIL', name, seen, flush=True)
    if not ok: bad.append(name)


class Page:
    """Just enough of the DevTools protocol, without extra packages."""
    def __init__(self): self.open()

    def open(self):
        pid = adb('shell', 'pidof', APP).split()[0]
        adb('forward', 'tcp:9222', f'localabstract:webview_devtools_remote_{pid}')
        page = [p for p in json.load(urllib.request.urlopen('http://127.0.0.1:9222/json')) if p['type'] == 'page'][0]
        path = page['webSocketDebuggerUrl'].split('/', 3)[3]
        self.s = socket.create_connection(('127.0.0.1', 9222), timeout=20); self.n = 0
        self.s.sendall(f'GET /{path} HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n'.encode())
        head = b''
        while b'\r\n\r\n' not in head: head += self.s.recv(1)

    def read(self, n):
        b = b''
        while len(b) < n:
            c = self.s.recv(n - len(b))
            if not c: raise EOFError
            b += c
        return b

    def js(self, code):
        try: return self.ask(code)
        except (EOFError, OSError) as e:
            print('info page went away, connecting again:', repr(e), flush=True)
            time.sleep(8); self.open(); return self.ask(code)

    def ask(self, code):
        self.n += 1
        m = json.dumps({'id': self.n, 'method': 'Runtime.evaluate', 'params': {'expression': code, 'awaitPromise': True, 'returnByValue': True}}).encode()
        size = bytes([0x80 | len(m)]) if len(m) < 126 else b'\xfe' + struct.pack('>H', len(m))
        self.s.sendall(b'\x81' + size + b'\0\0\0\0' + m)
        while True:
            _, n = self.read(2); n &= 127
            if n == 126: n = struct.unpack('>H', self.read(2))[0]
            elif n == 127: n = struct.unpack('>Q', self.read(8))[0]
            r = json.loads(self.read(n))
            if r.get('id') == self.n:
                if 'exceptionDetails' in r['result']: raise RuntimeError(r['result']['exceptionDetails'])
                return r['result']['result'].get('value')


def why_gone():
    """What Android itself knows about the end of the app. Filtered here, because the emulator's own grep can crash too."""
    log = adb('logcat', '-d', '-b', 'all'); open(f'{OUT}/logcat.txt', 'w').write(log)
    print('--- exit reasons\n' + adb('shell', 'dumpsys', 'activity', 'exit-info', APP)[:5000])
    print('--- crash log\n' + adb('logcat', '-d', '-b', 'crash')[-6000:])
    words = ('nieaufstehen', 'AndroidRuntime', 'FATAL', 'Fatal signal', 'lowmemory', 'lmkd', 'am_kill', 'am_proc_died', 'am_crash', 'sandboxed', 'Zygote', 'tombstone', ' nwa ', 'GPU process', 'EGL_', 'gralloc')
    print('--- log\n' + '\n'.join(l[:260] for l in log.splitlines() if any(w in l for w in words))[-16000:])
    print('--- not responding\n' + '\n'.join(l[31:200] for l in log.splitlines() if 'E ActivityManager' in l)[:3500])
    adb('root'); time.sleep(4); adb('wait-for-device')
    trace = adb('shell', 'ls -t /data/anr/* | while read f; do grep -q "Cmd line: %s" $f && cat $f && break; done' % APP); at = trace.find('"main"')
    print('--- main thread\n' + (trace[at:at + 5000] if at >= 0 else 'no trace'))
    print('--- memory\n' + adb('shell', 'cat', '/proc/meminfo')[:400], flush=True)


def stopped(kind, e, trace):
    sys.__excepthook__(kind, e, trace); why_gone()


sys.excepthook = stopped


def settle():
    """A fresh emulator is busy with itself for minutes. If Google Play services hang in that time, Android ends them
    and every app that is connected to them, such as Chrome, the keyboard or anything with a WebView."""
    old, calm = '', 0
    for i in range(40):
        time.sleep(10)
        gms = adb('shell', 'pidof', 'com.google.android.gms.persistent'); load = adb('shell', 'cat', '/proc/loadavg').split()[:1]
        try: quiet = bool(gms) and gms == old and float(load[0]) < 4
        except (IndexError, ValueError): quiet = False
        old, calm = gms, calm + 1 if quiet else 0
        if calm == 4: break
    print(f'info settled: {calm == 4} after {(i + 1) * 10} s, load {load}', flush=True)


def swept_away():
    """True only if the newest end of the app itself was Google Play services going down, never for a crash of ours."""
    ends = adb('shell', 'dumpsys', 'activity', 'exit-info', APP).split('ApplicationExitInfo #')[1:]
    own = [e for e in ends if f'process={APP} ' in e]
    return bool(own) and 'DEPENDENCY DIED' in own[0] and 'com.google.android.gms' in own[0]


def busy():
    """dumpsys asks the app on its main thread. While the page draws all the time, the answer is late, and leaving the app can hang."""
    seen = []
    for _ in range(4): t = time.time(); adb('shell', 'dumpsys', '-t', '20', 'activity', APP + '/app.nwa.MainActivity'); seen.append(round(time.time() - t, 2))
    return seen


def kept(was, now):
    """Nothing the player had may be smaller afterwards."""
    if isinstance(was, bool) or was is None: return now == was or not was
    if isinstance(was, (int, float)): return isinstance(now, (int, float)) and now >= was - .01
    if isinstance(was, dict): return isinstance(now, dict) and all(kept(v, now.get(k)) for k, v in was.items())
    if isinstance(was, list): return isinstance(now, list) and all(x in now for x in was)
    return now == was


def front(): return APP in adb('shell', 'dumpsys activity activities | grep -E "topResumedActivity|ResumedActivity"')


def start():
    print(adb('shell', 'am', 'start', '-W', '-n', APP + '/app.nwa.MainActivity'), flush=True)
    for i in range(60):
        time.sleep(1); why = ''
        try:
            p = Page()
            if p.js('!!window.zone'): return p
            why = 'page is there, game is not: ' + str(p.js('location.href + " " + document.title'))
        except Exception as e: why = repr(e)
        if i % 10 == 9: print('info waiting:', why, flush=True)
    shot('no_start'); raise RuntimeError('the game did not start')


print(adb('shell', 'dumpsys package com.google.android.webview | grep versionName'))
adb('shell', 'wm size 720x1560; wm density 320')  # fewer pixels to draw without a graphics card
adb('shell', 'settings put global hide_error_dialogs 1')  # a slow emulator complains about its own system UI
adb('shell', 'settings put secure immersive_mode_confirmations confirmed')  # Android's own hint about full screen covers the first start
settle()
print(adb('install', '-r', OLD or APK), flush=True)
adb('logcat', '-G', '8M')
adb('logcat', '-c')
for again in range(3):
    try: p = start(); time.sleep(20); p.js('1'); break
    except Exception:
        if again == 2 or not swept_away(): raise
        print('info Android ended the app together with Google Play services, starting it again', flush=True); settle()
print('info who holds the fonts provider:\n' + '\n'.join(l for l in adb('shell', 'dumpsys', 'activity', 'providers', 'com.google.android.gms/.fonts.provider.FontsProvider').splitlines() if 'nieauf' in l)[:900])
shot('1_start')
w, h = [int(x) for x in adb('shell', 'wm', 'size').split()[-1].split('x')]


def tap(p, what):
    """A real finger on an element of the page. The page sits below the camera hole."""
    at = p.js('(() => { const r = document.querySelector(%s)?.getBoundingClientRect(), d = devicePixelRatio; return r && [(r.x + r.width / 2) * d, (r.y + r.height / 2) * d, innerHeight * d]; })()' % json.dumps(what))
    if not at: return False
    adb('shell', 'input', 'tap', str(int(at[0])), str(int(h - at[2] + at[1]))); time.sleep(4); return True


def begin(p):
    """From the bedroom to the first phone's home screen, by tapping."""
    taps, seen = 0, ''
    for _ in range(25):  # on a slow emulator a scene can take many seconds to show its button
        seen = p.js("zone.view + ' ' + (zone.META.started === true) + ' ' + (document.getElementById('room')?.className ?? 'no room')")
        if p.js("zone.view in {home: 1, play: 1} && zone.META.started === true && !document.getElementById('room')"): break
        hit = tap(p, '#room .fill') or tap(p, '[data-do=wake]')
        taps += hit; hit or time.sleep(2)
    print(f'info {taps} taps, now at: {seen}', flush=True)
    return p.js('zone.view') in ('home', 'play') and p.js('zone.META.started') is True


version = p.js('nwaApp.state.version')
def press(*words):
    """Taps a button of Android's own by its text."""
    x = adb('shell', 'uiautomator dump /sdcard/w.xml >/dev/null 2>&1; cat /sdcard/w.xml')
    for word in words:
        m = re.search(r'text="%s"[^>]*bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"' % word, x, re.I)
        if m: a = [int(v) for v in m.groups()]; adb('shell', 'input', 'tap', str((a[0] + a[2]) // 2), str((a[1] + a[3]) // 2)); return word
    return re.findall(r'text="([^"]+)"', x)


def installed(): return adb('shell', f'dumpsys package {APP} | grep versionName').split('=')[-1].strip()


def ads(p, name):
    """A picture of every commercial, in German."""
    for i in range(8):
        p.js("document.documentElement.lang = 'de'; nwaApp.video(); 0"); time.sleep(3); small(f'{name}{i}'); adb('shell', 'input', 'keyevent', 'BACK'); time.sleep(2)


if SELF:
    was = installed(); begin(p); p.js('zone.S.cash = 123; zone.S.rounds = 5; zone.save()')
    news = any((time.sleep(3), p.js('nwaApp.state.update'))[1] for _ in range(20)); check('it finds the newer version', news, json.dumps(p.js('nwaApp.state.update')))
    if (sys.argv + [''] * 2)[3] == 'allowed': adb('shell', 'appops', 'set', APP, 'REQUEST_INSTALL_PACKAGES', 'allow')
    p.js("window.log = []; const say = nwaApp.onChange; nwaApp.onChange = () => { log.push(nwaApp.state.update.step + ' ' + nwaApp.state.update.part.toFixed(2)); say?.(); }; nwaApp.update().then(x => log.push('answer ' + x)); 0")
    for i in range(20):
        time.sleep(5)
        if installed() != was: break
        try: print('info', p.ask("JSON.stringify(log.splice(0))"), flush=True)
        except Exception as e: print('info page is quiet:', repr(e), flush=True)
        small(f'ask{i}'); print('info pressed', press('Settings', 'Update', 'Install', 'Allow from this source'), flush=True)
        if i and i % 4 == 0: adb('shell', 'input', 'keyevent', 'BACK')  # back from the settings page to the question
    check('it replaced itself', installed() != was, was + ' then ' + installed()); print('info pressed nothing' if not i else f'info after {i} rounds of questions')
    time.sleep(12); p = start(); time.sleep(4); small('after')
    check('the save is still there', p.js('zone.META.phones[1].cash') >= 123); check('nothing newer now', any((time.sleep(3), p.js('nwaApp.state.update') is None)[1] for _ in range(3)))
    print('info app log:\n' + adb('shell', 'logcat -d | grep " nwa " | cut -c1-220 | tail -20'))
    sys.exit(f'{len(bad)} failed: {bad}' if bad else 0)
if OLD:  # the friend's case: a save from the older app, then the new one straight over it
    begin(p)
    p.js("""(() => { const m = zone.META, a = m.phones[1]; Object.assign(a, { cash: 77, won: true, rounds: 31 }); Object.assign(a.up, { pay: 5, holes: 2, lives: 1 }); a.idle.ring = 3;
      zone.toPhone(2); Object.assign(m.phones[2], { cash: 26000, total: 60000, rounds: 19, loop: [1, 1, 0] }); m.phones[2].seen.start = 1; Object.assign(m.phones[2].up, { pay: 12, map1: 1, map2: 1 }); /* stuck in the tax office, with enough money */ m.phone = 2; zone.save(); })()""")
    could = p.js("(zone.META.phones[2].root === true) + ' ' + !!zone.canStop?.(zone.S)")
    price = p.js('zone.goalOf?.() ?? null')  # of the next phone, asked on the started phone 2
    time.sleep(3); old = json.loads(p.js('localStorage.getItem("nwa_zones_v2")')); open(f'{OUT}/save_old.json', 'w').write(json.dumps(old))
    print('info save of', version, json.dumps(old)[:1500], flush=True); shot('1a_old_app')
    if '--ads' in sys.argv: ads(p, 'old')
    adb('shell', 'am', 'force-stop', APP); time.sleep(12)
    said = adb('install', '-r', APK); check('the new app installs over the older one', 'Success' in said, said); time.sleep(5)
    p = start(); time.sleep(12); shot('1b_after_update')
    check('it is the new app', p.js('nwaApp.state.version') != version, version + ' then ' + p.js('nwaApp.state.version'))
    new = p.js('zone.META'); open(f'{OUT}/save_new.json', 'w').write(json.dumps(new))
    lost = [f'phone {k}: {f} was {v}, is {new["phones"].get(k, {}).get(f)}' for k, one in old['phones'].items() for f, v in one.items()
            if f in ('rounds', 'won', 'up', 'idle', 'done', 'best') and not kept(v, new['phones'].get(k, {}).get(f))]
    # since 0.13 all phones share one account, and what a phone calls cash is only that account in the phone's own units
    # (the units changed in 0.14), so money is compared on the account
    had = old.get('cash', sum(one.get('cash', 0) for one in old['phones'].values()))
    now = p.js('zone.META.cash')
    if now is None or now < had - .01: lost.append(f'account: had {had}, has {now}')
    check('the save is complete after the update', not lost and new['phone'] == old['phone'] and new['started'], str(lost))
    small('news'); check('the patch notes open', p.js('zone.view') == 'news', p.js('zone.view'))
    first = p.js("(zone.META.phones[2].root === true) + ' ' + zone.canStop(zone.S)")
    if [int(x) for x in re.findall(r'\d+', version)] < [0, 7]: check('phones from before the patcher count as rooted, who was stuck can go on', first == 'true true', first)
    else: check('root is as before and whoever could stop the alarm still can', first == could or first == could.replace('false', 'true') and first.split()[0] == could.split()[0], could + ' then ' + first)
    if [int(x) for x in re.findall(r'\d+', version)] >= [0, 14]:
        now_price = p.js('zone.goalOf()'); check('the next phone costs the same as before on a started phone', price is not None and abs(now_price - price) <= price * 1e-9, f'{price} then {now_price}')
    adb('shell', 'am', 'force-stop', APP); time.sleep(12)
    check('the page\'s own storage is gone', 'app_webview' not in adb('shell', f'run-as {APP} rm -rf app_webview; run-as {APP} ls'))
    p = start(); time.sleep(3); back = p.js('zone.META.phones')
    total = p.js('zone.META.cash')
    check('the app brings the save back', (total is None or total >= had - .01) and all((total is not None or kept(one.get('cash'), back.get(k, {}).get('cash'))) and bool(one.get('won')) == bool(back.get(k, {}).get('won')) for k, one in old['phones'].items()), json.dumps(back)[:300])
    adb('shell', 'pm', 'clear', APP); time.sleep(12); p = start(); time.sleep(20)
size = p.js('[innerWidth, innerHeight, devicePixelRatio].join()'); check('page has a size', not size.startswith('0'), size)
check('app bridge', p.js('typeof nwaApp?.video') == 'function', p.js('JSON.stringify(nwaApp.state)'))
shop = 'com.android.vending.BILLING' in adb('shell', 'dumpsys', 'package', APP)  # nwa.purchase in gradle.properties
check('test price arrives' if shop else 'nothing for sale', bool(p.js('nwaApp.state.price')) == shop)
check('vibration allowed', p.js('typeof navigator.vibrate') == 'function')
check('nothing from the network', p.js('fetch("https://example.com/").then(r => r.status, () => 0)') in (0, 404))
check('worker for sounds', p.js('''new Promise(ok => { const w = new Worker(URL.createObjectURL(new Blob(["postMessage(7)"]))); w.onmessage = e => ok(e.data); w.onerror = () => ok(0); setTimeout(ok, 5000, 0); })''') == 7)
check('touch gets from the title to the first phone', begin(p), p.js('zone.view')); shot('2_first_phone')
time.sleep(5); print('info waiting screen, the app answers after (s):', busy(), '(0.07 with nothing moving, 0.55 on 28.12.2026)', flush=True)
p.js('zone.S.cash = 123; zone.save()')
saved = p.js('JSON.parse(localStorage.getItem("nwa_zones_v2"))?.phones[1].cash'); check('save is written', saved == 123, str(saved))
adb('shell', 'input', 'keyevent', 'HOME'); hidden = any((time.sleep(3), p.js('document.hidden'))[1] for _ in range(10)); check('hidden in the background', hidden)
adb('shell', 'am', 'force-stop', APP); time.sleep(12)
p = start(); time.sleep(6); shot('3_second_start')
check('save survives a hard stop', (p.js('zone.META.phones[1].cash') or 0) >= 123)

p.js('window.nwaBack = () => true'); adb('shell', 'input', 'keyevent', 'BACK'); time.sleep(2)
check('back key goes to the game', front())
p.js('window.nwaBack = () => false'); adb('shell', 'input', 'keyevent', 'BACK'); away = any((time.sleep(2), not front())[1] for _ in range(6)); check('back key leaves from the home screen', away)
p = start(); time.sleep(2)

if shop:
    p.js('nwaApp.buy().then(x => window.bought = x); 0'); time.sleep(2); shot('4_test_purchase')
    for key in ('TAB', 'TAB', 'ENTER'): adb('shell', 'input', 'keyevent', key); time.sleep(1)
    time.sleep(2)
    check('test purchase', p.js('window.bought === true && nwaApp.state.noAds') is True)
    check('video is skipped once bought', p.js('nwaApp.video()') is True)
adb('shell', 'pm', 'clear', APP); time.sleep(12); p = start()  # Android's late cleanup would end a fresh start as well
time.sleep(2)
shot('6_fresh')

# a real round, and the back key inside the game
begin(p); p.js('zone.view') == 'play' or tap(p, '.grid [data-app=play]'); check('a round opens', p.js('zone.view') == 'play'); shot('5_round')
adb('shell', 'input', 'keyevent', 'BACK'); time.sleep(2); check('back key stays in the app during a round', front())
kind = p.js('nwaApp.state.ads')
if '--ads' in sys.argv: ads(p, 'new')
if kind == 'joke':
    for way in ('its own button', 'the back key'):
        p.js('window.seen = null; nwaApp.video().then(x => window.seen = x); 0'); time.sleep(4); shot('7_joke'); small('joke')
        check('a commercial covers the game', p.js('String(window.seen)') == 'null')
        if way == 'its own button': adb('shell', 'input', 'tap', str(w - 96), '140')
        else: adb('shell', 'input', 'keyevent', 'BACK')
        check('it closes at once with ' + way + ' and pays', any((time.sleep(2), p.js('window.seen === true && !document.hidden'))[1] for _ in range(6)))
if kind == 'google':
    shown = lambda: 'AdActivity' in adb('shell', 'dumpsys activity activities | grep -m1 ResumedActivity')
    came = False
    for _ in range(2):  # one that loads too slowly is kept for the next tap
        p.js('window.seen = null; nwaApp.video().then(x => window.seen = x); 0')
        came = came or any((time.sleep(2), shown())[1] for _ in range(20))
        if came: break
    if came:
        time.sleep(6); shot('7_video'); small('video')
        adb('shell', 'input', 'keyevent', 'BACK'); time.sleep(4); shot('8_video_closing'); small('closing')
        open_still = shown()
        print('info test video, still open after the back key:', open_still, '| answer:', p.js('String(window.seen)'), '| closed early:', p.js('nwaApp.state.closedEarly'))
    else: print('info no test video came')
sent = p.js("nwaApp.mail('nobody@example.com', 'Test & more', 'One\\ntwo')"); left = any((time.sleep(2), not front())[1] for _ in range(20))  # a mail app can take its time to open here
check('feedback opens a mail app, or says there is none', sent is left, f'{sent} {left}'); small('mail'); adb('shell', 'am', 'start', '-n', APP + '/app.nwa.MainActivity'); time.sleep(3)
if [int(x) for x in re.findall(r'\d+', p.js('nwaApp.state.version'))] >= [0, 17]:  # phone 6 draws up to five games at once since 0.17
    frames = '''new Promise(r => { const a = []; let t = performance.now(); requestAnimationFrame(function f(n) { a.push(n - t); t = n; if (a.length < 90 && performance.now() - a.start < 10000) requestAnimationFrame(f); else { a.shift(); a.sort((x, y) => x - y); r([a.length, Math.round(a[a.length >> 1]), Math.round(a[a.length * 19 / 20 | 0]), zone.game?.phase]); } }); a.start = performance.now(); })'''
    print('info frames on the first phone (count, median ms, slowest 5% ms, phase):', p.js("zone.go('home'); zone.go('play'); 0") or '', p.js(frames), flush=True)
    p.js("zone.go('home'); zone.S.won = true; zone.toPhone(6); zoneNew.old(.6, 1); 0"); time.sleep(2)  # old() gives the older phones some progress, their games are the dreams
    if p.js("!!document.querySelector('[data-do=wake]')"): tap(p, '[data-do=wake]'); time.sleep(2)
    p.js("Object.assign(zone.S, { up: { pay: 9, win3: 1, win4: 1, win5: 1, lives: 3 }, rounds: 9, root: true, seen: new Proxy({}, { get: (o, k) => k === 'mile' ? 9 : 1 }) }); zone.go('home'); 0"); time.sleep(1)
    tap(p, '.grid [data-app=play]'); p.js('zone.turn(0); zone.game.w.bossAt = 1e9; zone.game.w.need = 1e9; 0'); time.sleep(3)
    shot('9_dream'); small('dream')
    games = p.js('zoneNew.dream().at.length'); seen = p.js(frames); shot('9_dream_later'); small('later')
    print('info phone 6: games on screen', games, 'frames (count, median ms, slowest 5% ms, phase):', seen, flush=True)
    check('a round on phone 6 runs with several games', p.js('zone.view') == 'play' and games >= 2 and seen[0] >= 10, f'{games} {seen}')
log = adb('logcat', '-d', '-b', 'crash'); check('no crash', 'FATAL' not in log, log[-3000:] if 'FATAL' in log else '')
print('\n'.join(l for l in adb('logcat', '-d').splitlines() if 'chromium' in l and 'CONSOLE' in l)[-2000:])
print('info app log:\n' + adb('shell', 'logcat -d | grep -E " nwa |Process com.example.nieauf|Killing .*(nieauf|webview)|sandboxed|cr_Child|lowmemorykiller|GPU process|Fatal signal|DEBUG" | cut -c1-220 | tail -45'))
print('info crash log:', log[-1500:] or 'empty')
sys.exit(f'{len(bad)} failed: {bad}' if bad else 0)
