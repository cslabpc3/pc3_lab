import sys, socket, struct, threading, io, random, string, time, ctypes, json
import tkinter as tk
from PIL import Image, ImageTk

IS_MAC = (sys.platform == "darwin")

FRAME_MOUSE_MOVE      = 0x02
FRAME_MOUSE_CLICK     = 0x03
FRAME_SCREEN          = 0x04
FRAME_CURSOR          = 0x05
FRAME_KEY             = 0x06
FRAME_WHEEL           = 0x07
FRAME_CLIPBOARD       = 0x0B
FRAME_REQ_CLIPBOARD   = 0x0C
FRAME_CLIPBOARD_DATA  = 0x0D
FRAME_CTRL_REG        = 0x10

RESAMPLE = getattr(Image, "Resampling", Image).BILINEAR
MAX_DISPLAY_W = 1280
MAX_DISPLAY_H = 720

VK_MAP = {
    'Return': (0x0D, False), 'Escape': (0x1B, False), 'BackSpace': (0x08, False),
    'Tab': (0x09, False), 'space': (0x20, False),
    'Delete': (0x2E, True), 'Insert': (0x2D, True),
    'Home': (0x24, True), 'End': (0x23, True),
    'Prior': (0x21, True), 'Next': (0x22, True),
    'Left': (0x25, True), 'Up': (0x26, True), 'Right': (0x27, True), 'Down': (0x28, True),
    'Shift_L': (0x10, False), 'Shift_R': (0x10, False),
    'Control_L': (0x11, False), 'Control_R': (0x11, True),
    'Alt_L': (0x12, False), 'Alt_R': (0x12, True), 'Menu': (0x12, False),
    'Command_L': (0x11, False), 'Command_R': (0x11, True),
    'Caps_Lock': (0x14, False), 'Num_Lock': (0x90, True), 'Scroll_Lock': (0x91, False),
    'Print': (0x2C, True), 'Pause': (0x13, False),
    'minus': (0xBD, False), 'equal': (0xBB, False),
    'bracketleft': (0xDB, False), 'bracketright': (0xDD, False),
    'backslash': (0xDC, False), 'semicolon': (0xBA, False), 'apostrophe': (0xDE, False),
    'grave': (0xC0, False), 'comma': (0xBC, False), 'period': (0xBE, False), 'slash': (0xBF, False),
}

def keysym_to_vk(ks):
    if ks in VK_MAP:
        return VK_MAP[ks]
    if len(ks) == 1:
        c = ks.upper()
        if 'A' <= c <= 'Z':
            return (ord(c), False)
        if '0' <= c <= '9':
            return (ord(c), False)
    if ks.startswith('F') and ks[1:].isdigit():
        n = int(ks[1:])
        if 1 <= n <= 12:
            return (0x70 + n - 1, False)
    return (None, False)

def recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("EOF")
        buf += chunk
    return buf

class Controller:
    def __init__(self, host, port):
        self.root = tk.Tk()
        self.root.title("pc3_lab controller")
        self.root.geometry("1280x720")
        self.root.configure(bg="black")

        self.canvas = tk.Canvas(self.root, bg="black", highlightthickness=0, cursor="none")
        self.canvas.pack(fill=tk.BOTH, expand=True)

        self.img_item = self.canvas.create_image(0, 0, anchor=tk.NW)
        self.cursor_item = self.canvas.create_oval(-10, -10, 0, 0, outline="red", width=2)

        self.screen_sock = None
        self.ctrl_sock = None
        self.ctrl_send_lock = threading.Lock()
        self.connected = False

        self.canvas_w = 1280
        self.canvas_h = 720
        self.screen_size = (1920, 1080)

        self.source_img = None
        self.ready_img = None
        self.ready_frame_id = -1
        self.last_drawn_frame_id = -1
        self.frame_id = 0
        self.has_base = False
        self.draw_rect = (0, 0, 0, 0)
        self.ready_lock = threading.Lock()

        self.screen_cond = threading.Condition()
        self.pending_screen = None

        self.cursor = (0, 0)
        self.moving_until = 0
        self.buttons_down = set()

        self.ctrl_lock = threading.Lock()
        self.ctrl_events = []
        self.pending_move = None
        self.ctrl_wake = threading.Event()

        self.photo = None
        self.last_clip = None

        self.canvas.bind("<Motion>", self.on_mouse_move)
        self.canvas.bind("<ButtonPress-1>", lambda e: self.on_click(e, 1, 1))
        self.canvas.bind("<ButtonRelease-1>", lambda e: self.on_click(e, 1, 0))
        self.canvas.bind("<ButtonPress-2>", lambda e: self.on_click(e, 3, 1))
        self.canvas.bind("<ButtonRelease-2>", lambda e: self.on_click(e, 3, 0))
        self.canvas.bind("<ButtonPress-3>", lambda e: self.on_click(e, 2, 1))
        self.canvas.bind("<ButtonRelease-3>", lambda e: self.on_click(e, 2, 0))
        self.canvas.bind("<MouseWheel>", self.on_wheel)

        self.root.bind("<KeyPress>", lambda e: self.on_key(e, True))
        self.root.bind("<KeyRelease>", lambda e: self.on_key(e, False))

        self.root.bind("<Control-v>", self.on_paste_combo)
        self.root.bind("<Control-c>", self.on_copy_combo)
        if IS_MAC:
            self.root.bind("<Command-v>", self.on_paste_combo)
            self.root.bind("<Command-c>", self.on_copy_combo)

        self.root.after(100, self._exclude_from_capture)
        self.root.after(500, self.poll_clipboard)

        self.host = host
        self.port = port

        threading.Thread(target=self.screen_worker, daemon=True).start()
        threading.Thread(target=self.ctrl_sender_worker, daemon=True).start()

    def _exclude_from_capture(self):
        if not sys.platform.startswith("win"):
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x00000011)
        except Exception:
            pass

    def _send_on(self, sock, typ, payload):
        if sock is None:
            return
        hdr = struct.pack(">I", len(payload) + 1) + bytes([typ])
        try:
            sock.sendall(hdr + payload)
        except Exception:
            pass

    def send_ctrl(self, typ, payload):
        if self.ctrl_sock is None:
            return
        hdr = struct.pack(">I", len(payload) + 1) + bytes([typ])
        try:
            with self.ctrl_send_lock:
                self.ctrl_sock.sendall(hdr + payload)
        except Exception:
            pass

    def connect_to_relay(self, code):
        self.screen_sock = socket.create_connection((self.host, self.port), timeout=5)
        self.screen_sock.settimeout(None)
        self.screen_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        reg_screen = json.dumps({"code": code, "role": "screen"}).encode()
        self._send_on(self.screen_sock, FRAME_CTRL_REG, reg_screen)

        self.ctrl_sock = socket.create_connection((self.host, self.port), timeout=5)
        self.ctrl_sock.settimeout(None)
        self.ctrl_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        reg_ctrl = json.dumps({"code": code, "role": "ctrl"}).encode()
        self._send_on(self.ctrl_sock, FRAME_CTRL_REG, reg_ctrl)

        self.connected = True
        threading.Thread(target=self.read_screen_loop, daemon=True).start()
        threading.Thread(target=self.read_ctrl_loop, daemon=True).start()

    def read_screen_loop(self):
        while True:
            try:
                hdr = recv_exact(self.screen_sock, 5)
                n = struct.unpack(">I", hdr[:4])[0]
                typ = hdr[4]
                payload = recv_exact(self.screen_sock, n - 1)
            except Exception as ex:
                print("screen loop stopped:", ex)
                break

            if typ == FRAME_SCREEN and len(payload) >= 8:
                origW, origH = struct.unpack(">II", payload[:8])
                jpeg = payload[8:]
                with self.screen_cond:
                    self.pending_screen = (origW, origH, jpeg)
                    self.screen_cond.notify()

    def read_ctrl_loop(self):
        while True:
            try:
                hdr = recv_exact(self.ctrl_sock, 5)
                n = struct.unpack(">I", hdr[:4])[0]
                typ = hdr[4]
                payload = recv_exact(self.ctrl_sock, n - 1)
            except Exception as ex:
                print("ctrl loop stopped:", ex)
                break

            if typ == FRAME_CURSOR and len(payload) >= 8:
                x, y = struct.unpack(">ii", payload[:8])
                now = int(time.time() * 1000)
                if now > self.moving_until and not self.buttons_down:
                    self.cursor = (x, y)

            elif typ == FRAME_CLIPBOARD_DATA:
                try:
                    text = payload.decode("utf-8", errors="ignore")
                    self.root.after(0, self._set_local_clipboard, text)
                except Exception:
                    pass

    def _set_local_clipboard(self, text):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.last_clip = text
        except Exception:
            pass

    def poll_clipboard(self):
        try:
            txt = self.root.clipboard_get()
        except Exception:
            txt = ""
        if txt != self.last_clip:
            self.last_clip = txt
            if txt and self.connected:
                with self.ctrl_lock:
                    self.ctrl_events.append((FRAME_CLIPBOARD, txt.encode("utf-8")))
                self.ctrl_wake.set()
        self.root.after(500, self.poll_clipboard)

    def _queue_key(self, vk, ext, down):
        with self.ctrl_lock:
            self.ctrl_events.append((FRAME_KEY, bytes([vk, 1 if down else 0, 1 if ext else 0])))
        self.ctrl_wake.set()

    def _send_ctrl_v(self):
        self._queue_key(0x11, False, True)
        self._queue_key(0x56, False, True)
        self._queue_key(0x56, False, False)
        self._queue_key(0x11, False, False)

    def on_paste_combo(self, e):
        if self.connected:
            try:
                text = self.root.clipboard_get()
            except Exception:
                text = ""
            if text:
                with self.ctrl_lock:
                    self.ctrl_events.append((FRAME_CLIPBOARD, text.encode("utf-8")))
                self.ctrl_wake.set()
            self._send_ctrl_v()
        return "break"

    def on_copy_combo(self, e):
        if self.connected:
            self._queue_key(0x11, False, True)
            self._queue_key(0x43, False, True)
            self._queue_key(0x43, False, False)
            self._queue_key(0x11, False, False)
            threading.Timer(0.25, lambda: self.send_ctrl(FRAME_REQ_CLIPBOARD, b"")).start()
        return "break"

    def render_latest(self):
        img = self.source_img
        if img is None:
            return
        cw = max(1, self.canvas_w)
        ch = max(1, self.canvas_h)
        max_w = min(cw, MAX_DISPLAY_W)
        max_h = min(ch, MAX_DISPLAY_H)

        sw, sh = img.size
        if sw <= 0 or sh <= 0:
            return
        scale = min(max_w / sw, max_h / sh)
        dw = max(1, int(sw * scale))
        dh = max(1, int(sh * scale))
        resized = img.resize((dw, dh), RESAMPLE)
        ox = (cw - dw) // 2
        oy = (ch - dh) // 2
        with self.ready_lock:
            self.ready_img = resized
            self.ready_frame_id = self.frame_id
            self.draw_rect = (ox, oy, dw, dh)

    def screen_worker(self):
        while True:
            with self.screen_cond:
                while self.pending_screen is None:
                    self.screen_cond.wait()
                origW, origH, jpeg = self.pending_screen
                self.pending_screen = None
            try:
                img = Image.open(io.BytesIO(jpeg)).convert("RGB")
            except Exception:
                continue
            self.screen_size = (origW, origH)
            self.source_img = img
            self.frame_id += 1
            self.has_base = True
            self.render_latest()

    def canvas_to_remote(self, cx, cy):
        ox, oy, dw, dh = self.draw_rect
        if dw <= 0 or dh <= 0:
            return 0, 0
        x = int((cx - ox) * self.screen_size[0] / dw)
        y = int((cy - oy) * self.screen_size[1] / dh)
        x = max(0, min(self.screen_size[0] - 1, x))
        y = max(0, min(self.screen_size[1] - 1, y))
        return x, y

    def on_mouse_move(self, e):
        if not self.connected or not self.has_base:
            return
        x, y = self.canvas_to_remote(e.x, e.y)
        self.cursor = (x, y)
        now = int(time.time() * 1000)
        self.moving_until = now + 1000
        with self.ctrl_lock:
            self.pending_move = (x, y)
        self.ctrl_wake.set()

    def on_click(self, e, btn, down):
        self.canvas.focus_set()
        if down:
            self.buttons_down.add(btn)
        else:
            self.buttons_down.discard(btn)
        if not self.connected:
            return
        x, y = self.canvas_to_remote(e.x, e.y)
        self.cursor = (x, y)
        now = int(time.time() * 1000)
        self.moving_until = now + 1000
        payload = struct.pack(">iiBB", x, y, btn, down)
        with self.ctrl_lock:
            self.ctrl_events.append((FRAME_MOUSE_CLICK, payload))
        self.ctrl_wake.set()

    def on_wheel(self, e):
        if not self.connected:
            return
        x, y = self.canvas_to_remote(e.x, e.y)
        self.cursor = (x, y)
        now = int(time.time() * 1000)
        self.moving_until = now + 1000
        delta = int(e.delta)
        if IS_MAC:
            delta *= 120
        delta = max(-32768, min(32767, delta))
        payload = struct.pack(">iih", x, y, delta)
        with self.ctrl_lock:
            self.ctrl_events.append((FRAME_WHEEL, payload))
        self.ctrl_wake.set()

    def on_key(self, e, down):
        if not self.connected:
            return
        vk, ext = keysym_to_vk(e.keysym)
        if vk is None:
            return
        payload = bytes([vk, 1 if down else 0, 1 if ext else 0])
        with self.ctrl_lock:
            self.ctrl_events.append((FRAME_KEY, payload))
        self.ctrl_wake.set()
        return "break"

    def ctrl_sender_worker(self):
        while True:
            self.ctrl_wake.wait()
            self.ctrl_wake.clear()
            while True:
                with self.ctrl_lock:
                    move = self.pending_move
                    self.pending_move = None
                    events = self.ctrl_events
                    self.ctrl_events = []

                if move is not None:
                    self.send_ctrl(FRAME_MOUSE_MOVE, struct.pack(">ii", move[0], move[1]))

                for typ, payload in events:
                    self.send_ctrl(typ, payload)

                with self.ctrl_lock:
                    if self.pending_move is None and not self.ctrl_events:
                        break
                time.sleep(0.001)

    def tick_cursor(self):
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w > 10 and h > 10:
            self.canvas_w = w
            self.canvas_h = h
            ox, oy, dw, dh = self.draw_rect
            if dw > 0 and dh > 0:
                cx = ox + int(self.cursor[0] * dw / max(1, self.screen_size[0]))
                cy = oy + int(self.cursor[1] * dh / max(1, self.screen_size[1]))
                self.canvas.coords(self.cursor_item, cx - 5, cy - 5, cx + 5, cy + 5)
            else:
                self.canvas.coords(self.cursor_item, -10, -10, 0, 0)
        self.root.after(15, self.tick_cursor)

    def tick_screen(self):
        ready = None
        fid = -1
        rect = None
        with self.ready_lock:
            if self.ready_img is not None and self.ready_frame_id != self.last_drawn_frame_id:
                ready = self.ready_img
                fid = self.ready_frame_id
                rect = self.draw_rect
        if ready is not None:
            self.last_drawn_frame_id = fid
            try:
                self.photo = ImageTk.PhotoImage(ready)
                self.canvas.itemconfig(self.img_item, image=self.photo)
                if rect:
                    self.canvas.coords(self.img_item, rect[0], rect[1])
            except Exception:
                pass
        self.root.after(50, self.tick_screen)

    def run(self):
        self.tick_cursor()
        self.tick_screen()
        self.root.mainloop()

def random_code(n=6):
    return "".join(random.choices(string.ascii_uppercase + string.digits, k=n))

if __name__ == "__main__":
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 9000
    code = sys.argv[3].upper() if len(sys.argv) > 3 else random_code()

    link = "http://%s:8080/dl?c=%s" % (host, code)
    print("=" * 50)
    print("SESSION CODE:", code)
    print("TARGET LINK: ", link)
    print("=" * 50)
    sys.stdout.flush()

    ctrl = Controller(host, port)
    ctrl.root.title("pc3_lab controller | CODE: %s | %s" % (code, link))
    ctrl.connect_to_relay(code)
    ctrl.run()